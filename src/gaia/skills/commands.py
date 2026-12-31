# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Which of a skill's commands read and which change something.

A list comes from the package's author (:data:`COMMANDS_FILENAME`) or is drafted by
the model that reviews the package. Neither is believed: :func:`build_commands` keeps
an entry only when its command stands word for word in the package, takes the
program, sub-command and flags from those words, and moves a "read" to the changes
when :func:`writes_in` or the command's own verb says otherwise. A command that is
not on the list counts as a change.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Iterable, Optional, Sequence

from gaia.skills.audit.package import SCRIPT_SUFFIXES, TextFile
from gaia.skills.errors import SkillValidationError
from gaia.skills.lock import (
    KIND_CHANGE,
    KIND_IRREVERSIBLE,
    KIND_READ,
    ReviewedCommand,
)
from gaia.skills.script_effects import (
    has_groups_in_groups,
    only_posts,
    tells_apart,
    writes_in,
)

#: The optional list an author can ship at the top of the skill folder.
COMMANDS_FILENAME = "gaia-commands.json"
MAX_COMMANDS = 200
MAX_LABEL = 80
MAX_TEMPLATE = 200

_RANK = {KIND_READ: 0, KIND_CHANGE: 1, KIND_IRREVERSIBLE: 2}

INTERPRETERS = frozenset(
    {"python", "python3", "pythonw", "py", "node", "bash", "sh", "pwsh", "powershell"}
)
#: Programs that can do anything, or that GAIA already has its own rules for: a
#: skill's list never decides what they may do.
GENERAL_PROGRAMS = INTERPRETERS | frozenset(
    "cmd zsh fish ksh dash env sudo doas eval exec xargs ssh scp curl wget nc ncat "
    "git gh npm npx pnpm yarn pip pip3 pipx uv uvx cargo go gem brew winget choco "
    "scoop apt apt-get dnf yum pacman snap docker podman kubectl make perl ruby php "
    "awk sed find rm mv cp mkdir rmdir chmod chown ln cat type copy del move echo "
    "printf tee dd kill reg schtasks crontab systemctl osascript open start cd set "
    "export source test ls dir gaia gaiacpp gaiapy lemonade "
    # Everyday tools with no account: a skill that uses one doesn't own it.
    "ffmpeg ffprobe jq yq rg fd grep head tail wc sort cut tr sqlite3 magick "
    "convert pandoc tesseract 7z tar zip unzip gzip openssl code notepad".split()
)

_CHANGE_VERBS = frozenset(
    "add append approve archive assign attach block book cancel clear close comment "
    "complete copy create decline delete deny destroy disable drop edit enable "
    "execute forward import insert install invite join leave link login logout mark "
    "merge move mute patch pin post publish purge push put react reassign reject "
    "remove rename reopen reply reset resolve respond restore revoke rotate run "
    "save schedule send set share snooze start stop submit subscribe sync trash "
    "transition unassign unlink unpin unshare unsubscribe update upload vote write".split()
)
_IRREVERSIBLE_VERBS = frozenset("delete destroy purge trash".split())
_READ_VERBS = frozenset(
    "check count describe diff download export fetch find get history info inspect "
    "list lookup me overview profile query read search show stats status summary "
    "view whoami".split()
)
#: Read words that also name a thing: `history wipe`, `tasks check 12`.
_READS_OR_NAMES = frozenset(
    "check count diff export history info me overview profile stats status "
    "summary".split()
)
#: Change words that are ordinary filters as flags: `--start 2026-01-01`.
_FILTER_WORDS = frozenset("block leave link run start stop".split())
#: Change words that also name a thing, and what a flag can ask of one: `--post-id 5`.
_ALSO_A_THING = frozenset(
    "book close comment forward invite merge patch pin post publish schedule share "
    "sync upload vote".split()
)
_PROPERTIES = frozenset(
    "after before by count date id ids key name since status time token type".split()
)
_LIKE_A_SUBCOMMAND = re.compile(r"[a-z][a-z0-9_-]*")
#: Flags that make a raw request, show a sign-in, or pick another one.
_RISKY_FLAG = re.compile(
    r"^--?(?:x|request|method|data|raw|verbose|debug|trace|show-?token|token|password|"
    r"secret|profile|account|as|apply|impersonate|force|yes|delete|remove|output|out|o|"
    r"save|write|download|(?:save|output|out|download)-(?:dir|file|path|to)|"
    r"(?:archive|delete|remove|destroy|purge|trash|send|reply|publish|approve|revoke|"
    r"upload)(?:-(?:all|old|it|now|after))?|mark-[\w-]+)$",
    re.IGNORECASE,
)
_BLANK = re.compile(r"\{([^{}]*)\}")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*")


@dataclass
class DraftCommand:
    """One command as the author or the model wrote it down."""

    command: str
    kind: str = KIND_CHANGE
    label: str = ""
    template: str = ""

    @classmethod
    def from_dict(cls, data: Any) -> Optional["DraftCommand"]:
        if not isinstance(data, dict) or not isinstance(data.get("command"), str):
            return None
        kind = data.get("kind")
        return cls(
            command=data["command"].strip(),
            # Anything but a clear "read" is a change.
            kind=kind if isinstance(kind, str) and kind in _RANK else KIND_CHANGE,
            label=_line(data.get("label"), MAX_LABEL),
            template=_line(data.get("template"), MAX_TEMPLATE),
        )


@dataclass
class CommandList:
    """The checked list, and what a person should know about it."""

    commands: list[ReviewedCommand] = field(default_factory=list)
    #: Command id -> why GAIA moved it from the reads to the changes.
    flagged: dict[str, str] = field(default_factory=dict)
    #: Commands that were offered and left out; they count as changes.
    unsorted: list[str] = field(default_factory=list)
    #: ``author`` or ``gaia``; empty when there is no list.
    drafted_by: str = ""
    #: Command id -> the package's own line for it, where that line runs as written.
    examples: dict[str, str] = field(default_factory=dict)


def _line(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())[
        :limit
    ]


def author_list(files: Iterable[TextFile]) -> Optional[list[DraftCommand]]:
    """The list the package ships, or None when it ships none.

    Raises:
        SkillValidationError: the file is there and can't be read.
    """
    file = next((f for f in files if f.path == COMMANDS_FILENAME), None)
    if file is None:
        return None
    try:
        data = json.loads(file.text)
    except ValueError as exc:
        raise SkillValidationError(
            f"{COMMANDS_FILENAME} is not valid JSON: {exc}. Fix it, or remove it and "
            "GAIA will draft the list."
        ) from exc
    items = data.get("commands") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise SkillValidationError(
            f"{COMMANDS_FILENAME} needs a 'commands' list. Fix it, or remove it and "
            "GAIA will draft the list."
        )
    drafts = [DraftCommand.from_dict(item) for item in items[:MAX_COMMANDS]]
    if any(d is None or not d.command for d in drafts):
        raise SkillValidationError(
            f"Every item in {COMMANDS_FILENAME} needs a 'command'. Fix it, or remove "
            "it and GAIA will draft the list."
        )
    return drafts  # type: ignore[return-value]


def author_setup(files: Iterable[TextFile]) -> list[dict[str, Any]]:
    """The setup steps in the author's list, raw; checked like a model's draft."""
    file = next((f for f in files if f.path == COMMANDS_FILENAME), None)
    data = json.loads(file.text) if file else {}
    steps = data.get("setup") if isinstance(data, dict) else None
    if steps is None:
        return []
    if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
        raise SkillValidationError(
            f"'setup' in {COMMANDS_FILENAME} must be a list of steps. Fix it, or remove "
            "it and GAIA will look for the steps itself."
        )
    return steps


def runs_own_tool(command: str, scripts: Iterable[str]) -> bool:
    """Whether *command* is plain and runs one of *scripts* or a named program.

    False for a shell line, an interpreter on its own, and a program that can do
    anything or that GAIA has its own rules for.
    """
    from gaia.skills.package_command import program_name, words_of

    words = words_of(command)
    if not words:
        return False
    name, own = program_name(words[0]), {PurePosixPath(s).name for s in scripts}
    if name in INTERPRETERS:
        return len(words) > 1 and PurePosixPath(words[1]).name in own
    if "/" in words[0] or PurePosixPath(words[0]).suffix.lower() in SCRIPT_SUFFIXES:
        return PurePosixPath(words[0]).name in own
    return name not in GENERAL_PROGRAMS


def only_reads(command: str, files: Sequence[TextFile]) -> bool:
    """Whether *command* looks something up and nothing in it says otherwise."""
    parsed = parse_command(command, [f.path for f in files if f.is_script])
    return parsed is not None and not _why_not_a_read(parsed, files)


def _runs_as_written(command: str) -> bool:
    words = shlex.split(command.replace("\\", "/"), posix=True)
    return not any(_is_placeholder(word) for word in words[1:])


def test_read(listed: CommandList) -> tuple[str, str]:
    """``(command id, line)`` of the read that best shows the skill works, or blanks.

    One that names the signed-in person comes first; one that needs a real id from
    the service can't be chosen.
    """
    best: tuple[int, str, str] = (99, "", "")
    for command in listed.commands:
        line = listed.examples.get(command.id)
        if command.kind != KIND_READ or not line:
            continue
        verbs = _verb_words(" ".join([command.program, *command.subcommand]))
        rank = 0 if verbs & {"whoami", "me", "profile"} else 1
        rank += 0 if rank == 0 or verbs & {"list", "search", "query"} else 1
        if verbs & {"version", "check"}:
            rank = 3
        if rank < best[0]:
            best = (rank, command.id, line)
    return best[1], best[2]


def appears_in(command: str, files: Iterable[TextFile]) -> bool:
    """Whether *command* stands word for word in the package's own text."""
    wanted = command.strip()
    if not wanted or "\n" in wanted:
        return False
    # Whole words: "tool list" must not be found inside "tool list-secrets".
    pattern = re.compile(
        rf"(?<![\w./\\-]){re.escape(wanted)}(?![\w-])",
    )
    return any(f.path != COMMANDS_FILENAME and pattern.search(f.text) for f in files)


@dataclass
class _Parsed:
    program: str
    is_script: bool
    subcommand: list[str]
    flags: list[str]
    switches: list[str]
    positionals: int
    #: The plain arguments themselves.
    plain: list[str] = field(default_factory=list)


def _is_placeholder(word: str) -> bool:
    return bool(re.search(r"[<>\[\]{}$]|\.\.\.|…", word)) or (
        word.isupper() and len(word) > 1
    )


def parse_command(command: str, scripts: Iterable[str]) -> Optional[_Parsed]:
    """The program, sub-command and flags in *command*; None when it isn't plain."""
    if re.search(r"[|;&`\n]|\$\(|(?<!\S)\d?>", command):
        return None
    try:
        words = shlex.split(command.replace("\\", "/"), posix=True)
    except ValueError:
        return None
    if not words:
        return None
    head = PurePosixPath(words[0]).name.lower()
    head = head[:-4] if head.endswith(".exe") else head
    known = set(scripts)
    is_script = False
    if head in INTERPRETERS:
        words = words[1:]
        if not words or words[0].startswith("-"):
            return None
        is_script = True
    program = words[0].removeprefix("./")
    if is_script or PurePosixPath(program).suffix.lower() in SCRIPT_SUFFIXES:
        is_script = True
        # An example may start at the skill folder or inside scripts/.
        matches = [s for s in known if s == program or s.endswith("/" + program)]
        if not matches:
            tail = [s for s in known if program.endswith("/" + s)]
            matches = tail
        if len(matches) != 1:
            return None
        program = matches[0]
    elif "/" in program or head in GENERAL_PROGRAMS:
        return None
    parsed = _Parsed(program, is_script, [], [], [], 0)
    rest = words[1:]
    i = 0
    while i < len(rest):
        word = rest[i]
        if word == "--" or (word.startswith("-") and "=" in word):
            return None
        if word.startswith("-") and len(word) > 1:
            if word in parsed.flags or word in parsed.switches:
                return None
            if i + 1 < len(rest) and not rest[i + 1].startswith("-"):
                parsed.flags.append(word)
                i += 1
            else:
                parsed.switches.append(word)
        elif (
            not parsed.flags
            and not parsed.switches
            and not parsed.positionals
            and re.fullmatch(r"[a-z][a-z0-9_-]*", word)
            and not _is_placeholder(word)
            and _verb_words(word) & (_CHANGE_VERBS | _READ_VERBS | _NOUNS)
        ):
            parsed.subcommand.append(word)
        else:
            parsed.positionals += 1
            parsed.plain.append(word)
        i += 1
    return parsed


#: Things a sub-command can name before its verb ("events list").
_NOUNS = frozenset(
    "account accounts alert alerts asset assets attachment attachments auth board boards "
    "calendar calendars channel channels chat chats children comment comments "
    "config contact contacts customer customers device devices document documents draft drafts event events field "
    "fields file files folder folders group groups inbox invoice invoices issue issues item items "
    "label labels mail meeting meetings member members message messages note "
    "notes order orders page pages people product products project projects record records recording recordings "
    "release releases report reports room rooms space spaces sprint sprints task "
    "tasks team teams thread threads ticket tickets transcript transcripts "
    "transitions type types user users version versions watcher watchers worklog "
    "worklogs".split()
)


def _verb_words(word: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(word.replace("_", " ").replace("-", " "))}


def changing_word(words: Iterable[str]) -> str:
    """The first of *words* that says it changes something, or ``""``."""
    verbs = {verb for word in words for verb in _verb_words(word)}
    return next(iter(sorted((verbs & _CHANGE_VERBS) - _NOUNS)), "")


def says_it_reads(words: Iterable[str]) -> bool:
    """Whether one of *words* is a word for looking something up."""
    return any(_verb_words(word) & _READ_VERBS for word in words)


def names_a_lookup(words: Sequence[str]) -> bool:
    """`gh run list`, `acme search update`: the change verb is a thing or a query."""
    if len(words) < 2:
        return False
    first = words[0].lower()
    if first == "run":
        return bool(_verb_words(words[1]) & _READ_VERBS)
    # `acme search delete 5` has more to say than a query.
    return len(words) == 2 and first in ("search", "find", "query", "lookup")


def _is_risky(flag: str) -> bool:
    """`--delete`, `--close-all`; not `--start 2026-01-01` or `--post-id 5`."""
    words = flag.lstrip("-").lower().split("-")
    asks = len(words) > 1 and words[0] in _ALSO_A_THING and words[-1] in _PROPERTIES
    return bool(_RISKY_FLAG.match(flag)) or (
        words[0] in _CHANGE_VERBS - _FILTER_WORDS and not asks
    )


def _why_not_a_read(parsed: _Parsed, files: Sequence[TextFile]) -> str:
    verbs: set[str] = set()
    for word in parsed.subcommand:
        verbs |= _verb_words(word)
    if changing := changing_word(parsed.subcommand):
        return f"its name says it can {changing}"
    risky = next(filter(_is_risky, parsed.flags + parsed.switches), "")
    if risky:
        return f"{risky} can do more than read"
    script = next((f for f in files if f.path == parsed.program), None)
    if script is not None:
        why = writes_in(script, files, parsed.subcommand)
        # A search is often a POST. Where the script doesn't show which part a
        # sub-command runs, its own words are all there is to go by.
        apart = tells_apart(script, parsed.subcommand)
        reads = _READ_VERBS
        if parsed.positionals or parsed.flags:
            reads = reads - {"check"}  # `tasks check --id 12` may tick it off
        if not apart and (
            any(map(_LIKE_A_SUBCOMMAND.fullmatch, parsed.plain))
            or (parsed.positionals and has_groups_in_groups(script))
        ):
            reads = reads - _READS_OR_NAMES  # `history wipe` empties it
        if why and not (
            verbs & reads
            and (not apart or only_posts(script, files, parsed.subcommand))
        ):
            return f"the script {why}"
    elif not verbs & _READ_VERBS:
        # Nothing here shows what a program outside the package does.
        return "its name doesn't say that it only reads"
    return ""


def _sentence(draft: DraftCommand, parsed: _Parsed) -> str:
    """The draft's sentence when its blanks fit the command, else a plain one."""
    blanks = _BLANK.findall(draft.template)
    numbers = [int(b) for b in blanks if b.isdigit() and len(b) <= 3]
    named = [b for b in blanks if not b.isdigit()]
    fits = (
        bool(draft.template)
        and set(numbers) == set(range(1, parsed.positionals + 1))
        and set(named) == set(parsed.flags)
    )
    if fits:
        return draft.template
    text = draft.label or " ".join([parsed.program, *parsed.subcommand])
    text = text.replace("{", "(").replace("}", ")")
    parts = [f"{{{n}}}" for n in range(1, parsed.positionals + 1)]
    parts += [f"{flag.lstrip('-')}: {{{flag}}}" for flag in parsed.flags]
    return f"{text}: {', '.join(parts)}" if parts else text


def _command_id(parsed: _Parsed, taken: set[str]) -> str:
    stem = PurePosixPath(parsed.program).stem if parsed.is_script else parsed.program
    base = ".".join([stem, *parsed.subcommand]).lower()
    base = re.sub(r"[^a-z0-9._-]+", "-", base).strip("-.") or "command"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}.{n}", n + 1
    return name


def build_commands(
    drafts: Iterable[DraftCommand],
    files: Sequence[TextFile],
    *,
    drafted_by: str,
) -> CommandList:
    """Check *drafts* against the package and turn the good ones into a list.

    One command per shape: two drafts for the same program, sub-command and number
    of plain arguments are joined, and the stricter kind wins.
    """
    out = CommandList(drafted_by=drafted_by)
    scripts = [f.path for f in files if f.is_script]
    shapes: dict[tuple, tuple[DraftCommand, _Parsed]] = {}
    examples: dict[tuple, str] = {}
    for draft in list(drafts)[:MAX_COMMANDS]:
        parsed = (
            parse_command(draft.command, scripts)
            if appears_in(draft.command, files)
            else None
        )
        if parsed is None:
            if draft.command and draft.command not in out.unsorted:
                out.unsorted.append(_line(draft.command, MAX_TEMPLATE))
            continue
        key = (parsed.program, tuple(parsed.subcommand), parsed.positionals)
        # An argument may be an id only the service knows, so it isn't an example.
        if not parsed.positionals and _runs_as_written(draft.command):
            examples.setdefault(key, draft.command)
        if key not in shapes:
            shapes[key] = (draft, parsed)
            continue
        kept, seen = shapes[key]
        seen.plain += parsed.plain
        for name in ("flags", "switches"):
            mine = getattr(seen, name)
            mine += [f for f in getattr(parsed, name) if f not in mine]
        if set(seen.flags) & set(seen.switches):
            # One flag used both ways: GAIA can't tell what follows it.
            both = set(seen.flags) & set(seen.switches)
            seen.flags = [f for f in seen.flags if f not in both]
            seen.switches = [f for f in seen.switches if f not in both]
        if _RANK[draft.kind] > _RANK[kept.kind]:
            shapes[key] = (
                DraftCommand(kept.command, draft.kind, draft.label, draft.template),
                seen,
            )
    taken: set[str] = set()
    for key, (draft, parsed) in shapes.items():
        name = _command_id(parsed, taken)
        taken.add(name)
        if key in examples:
            out.examples[name] = examples[key]
        kind = draft.kind
        verbs = set().union(*(_verb_words(w) for w in parsed.subcommand), set())
        if kind == KIND_READ:
            why = _why_not_a_read(parsed, files)
            if why:
                kind = KIND_CHANGE
                out.flagged[name] = why
        if kind == KIND_CHANGE and verbs & _IRREVERSIBLE_VERBS:
            kind = KIND_IRREVERSIBLE
        out.commands.append(
            ReviewedCommand(
                id=name,
                program=parsed.program,
                kind=kind,
                label=draft.label or " ".join([parsed.program, *parsed.subcommand]),
                template=_sentence(draft, parsed),
                subcommand=parsed.subcommand,
                flags=sorted(parsed.flags),
                switches=sorted(parsed.switches),
            )
        )
    return out


__all__ = [
    "COMMANDS_FILENAME",
    "CommandList",
    "DraftCommand",
    "GENERAL_PROGRAMS",
    "appears_in",
    "author_list",
    "author_setup",
    "build_commands",
    "only_reads",
    "parse_command",
    "runs_own_tool",
    "test_read",
    "writes_in",
]
