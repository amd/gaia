# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Whether a skill's script only reads, judged from its text without running it.

A script that works out a name or a request at run time isn't caught here: the
model's review and the skill's level cover those.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from itertools import takewhile
from pathlib import PurePosixPath
from typing import Iterable, Iterator, Optional, Sequence

from gaia.skills.audit.package import TextFile

UNREADABLE = "can't be read"

_EXEC_FORMS = ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")
#: Modules and calls a Python file needs before it can run another file.
_STARTS_PROGRAMS = frozenset(
    {"subprocess", "runpy", "pty", "popen", "exec", "startfile"}
    | {"create_subprocess_exec", "create_subprocess_shell", "SourceFileLoader"}
    | {"spec_from_file_location"}
    | {f"{verb}{form}" for verb in ("exec", "spawn") for form in _EXEC_FORMS}
)
#: What takes a function and the arguments to call it with.
_HANDED_TO = frozenset({"map", "submit", "partial", "to_thread"})
_CALLS_IT = _HANDED_TO | frozenset(
    "starmap imap imap_unordered apply apply_async map_async starmap_async "
    "run_in_executor run_sync call_soon call_later Thread Process Timer".split()
)
#: What sends requests is usually called one of these.
_SENDER = re.compile(r"session|client|http|api|request|conn", re.IGNORECASE)
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_METHOD_NAMES = ("method", "verb", "http_method")
#: Stands for the method in "sends a … request".
_CHOSEN_LATER = "chosen-as-it-runs"
_CHOSEN_LATER_SAID = "sends a request it only decides on as it runs"
#: The place of an argument a call can only give by name.
_BY_NAME_ONLY = 1_000_000
_WRITE_CALLS = frozenset({"post", "put", "patch", "delete"})
_DELETIONS = frozenset({"unlink", "rmdir", "rmtree", "remove", "removedirs"})
#: Saving a file counts in the script itself; a shared helper often keeps a cache.
_SAVES = frozenset({"rename", "renames", "replace", "write_text", "write_bytes"})
_WRITE_TEXT = re.compile(
    # -sXPOST: the flag may follow others that take no value.
    r"""(?:method|-X|(?-i:(?<![\w-])-[a-zA-Z]+X)|--request|-Method)\s*(?:[=:]\s*)?["']?(?:POST|PUT|PATCH|DELETE)\b"""
    r"""|\.(?:post|patch)\s*\(|--post-(?:data|file)\b"""
    # A Set or a query string has a delete of its own.
    r"""|(?:axios|http|client|api|got|agent|request|session)s?\.(?:put|delete)\s*\(""",
    re.IGNORECASE,
)
#: The closing quote is optional so that an unclosed one is read once, not retried.
_QUOTED = re.compile(r""""(?:[^"\\\n]|\\.)*"?|'[^'\n]*'?""")
_CURL = re.compile(r"\bcurl\b[^\n|;]*")
_RUN_INSIDE = re.compile(r"\$\([^()]*\)")
_TEMP_NAME = r"[\"']?\$\{?(?=\w*?(?:tmp|temp))\w+\}?[\"']?"
#: `rm -f "$tmp"` after mktemp tidies up what the script itself made.
_OWN_TEMP = re.compile(
    r"\brm(?:[ \t]+-\w+)*(?:[ \t]+" + _TEMP_NAME + r"(?=[\s;&|)'\"]|$))+"
    r"[ \t]*(?=$|[\n;&|)]|['\"][ \t]+(?:EXIT|INT|TERM|HUP|0)\b)",
    re.IGNORECASE,
)
#: A helper that only gets or renews a sign-in posts to do it: how its name starts,
#: and what it is about.
_GETS = frozenset(
    "get fetch acquire refresh renew request ensure load exchange".split()
)
_SIGN_IN = frozenset(
    "token tokens auth oauth oauth2 authentication authorization authenticated "
    "authorized credential credentials".split()
)
_SIGN_IN_FIELDS = frozenset(
    {"grant_type", "refresh_token", "client_id", "password", "device_code"}
)
#: Where a sign-in is got or renewed: posting there changes nothing of the person's.
_SIGN_IN_ADDRESS = re.compile(
    r"https://(?P<before>[A-Za-z0-9.-]+/(?:[^?#\s]*/)?)"
    r"(?:token|access_token|devicecode|device/code|device_authorization|auth[nz]?)/?"
)
#: Decorators that don't hand the function to something that may call it.
_PLAIN_DECORATORS = frozenset(
    "staticmethod classmethod property cached_property cache lru_cache wraps "
    "contextmanager abstractmethod dataclass".split()
)
_TEMP_FILE = re.compile(r"\.te?mp$", re.MULTILINE)
_FINDS_BY_NAME = frozenset({"globals", "locals", "vars", "eval", "exec"})
_NAME_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+[0-9]*")
#: SQL that changes rows; adding some counts in the script itself, like a saved file.
_SQL_CALLS = frozenset({"execute", "executemany", "executescript"})
_SQL_CHANGES = re.compile(
    r"\s*(?:(?:DELETE|UPDATE|DROP|ALTER|TRUNCATE|MERGE)\b"
    # WITH old AS (…) DELETE FROM t
    r"|WITH\b[\s\S]*\b(?:DELETE\s+FROM|UPDATE\s+\S+\s+SET|INSERT\s+INTO|MERGE\s+INTO)\b)",
    re.IGNORECASE,
)
_SQL_COMMENT = re.compile(r"--[^\n]*|/\*[^*]*(?:\*(?!/)[^*]*)*\*/")
_SQL_ADDS = re.compile(r"\s*(?:INSERT|REPLACE|CREATE)\b", re.IGNORECASE)
_SENDS_MAIL = frozenset({"send_message", "sendmail"})
_RUN_CALLS = frozenset(
    {
        "run",
        "Popen",
        "call",
        "check_call",
        "check_output",
        "getoutput",
        "system",
        "popen",
        "create_subprocess_exec",
        "create_subprocess_shell",
    }
    | {f"{verb}{form}" for verb in ("exec", "spawn") for form in _EXEC_FORMS}
)
#: How many forms of one command are looked at.
_MOST_WAYS = 128
_MOST_WORDS = 200
#: How many helpers deep a method is followed; past that it counts as unknown.
_MOST_HANDED_ON = 8
#: What hands on the words it is given.
_KEEPS_WORDS = frozenset(
    "append extend insert list tuple copy deepcopy chain join".split()
)
_COMMAND_MODULES = frozenset({"subprocess", "os", "asyncio", "pty"})
_CURL_SENDS = re.compile(
    # A short flag may have its value attached (-d@body.json), after flags without one.
    r"\s(?:-[aBfgGiIjJklLMnNOpqRsSvV0-6#]*[dFT]"
    r"|(?:--data[\w-]*|--form[\w-]*|--upload-file|--json)(?=[\s='\"]|$))"
)
_CURL_GETS = re.compile(r"\s(?:-[a-zA-Z]*G|--get)(?=\s|$)")
_SHELL_DELETES = re.compile(
    r"(?:^|[\n;&|(`{]|\b(?:sudo|do|then|else|xargs|exec|command|nohup|time)\b"
    r"(?:[ \t]+-\S+)*)[ \t]*(?:rm|rmdir|shred)[ \t]|\bRemove-Item\b"
    r"|[ \t]-delete(?=[\s;|)]|$)|-exec(?:dir)?[ \t]+(?:rm|rmdir)\b"
    r"|\b(?:unlink|rm|rmdir)(?:Sync)?\(",
    re.IGNORECASE,
)


def writes_in(
    file: TextFile, files: Sequence[TextFile] = (), subcommand: Sequence[str] = ()
) -> str:
    """Why *file* looks like it changes something; empty when nothing says so.

    Counts what it reaches in the package's other *files*: the functions it names in
    the modules it imports, and the whole of any script it runs by file name. With
    a *subcommand* the script hands to a function of its own, only what that reaches.
    """
    try:
        return _Reading(file, files, subcommand).why()
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return UNREADABLE


def only_posts(
    file: TextFile, files: Sequence[TextFile] = (), subcommand: Sequence[str] = ()
) -> bool:
    """Whether all that :func:`writes_in` could say is a POST, as a search may be."""
    try:
        whys = set(_Reading(file, files, subcommand).whys())
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return whys <= {"sends a POST request", "sends data"}


def tells_apart(file: TextFile, subcommand: Sequence[str]) -> bool:
    """Whether *file* shows which of its functions *subcommand* runs."""
    try:
        return (
            _is_python(file) and _others(ast.parse(file.text), subcommand) is not None
        )
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False


def has_groups_in_groups(file: TextFile) -> bool:
    """Whether a sub-command of *file* may have sub-commands of its own."""
    try:
        return _is_python(file) and _groups_in_groups(ast.parse(file.text))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return True


def _is_python(file: TextFile) -> bool:
    return file.path.lower().endswith((".py", ".pyw"))


def _can_run(file: TextFile) -> bool:
    return file.is_script or _is_python(file)


_SHELL_FILES = (".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd")
_SHELL_PARTS = re.compile(
    r"""\\.|"(?:[^"\\]|\\.)*"|'[^']*'|(?<![^\s;&|(])\#[^\n]*""", re.DOTALL
)
_HEREDOC = re.compile(r"(?<!<)<<(?!<)-?[ \t]*['\"\\]?([A-Za-z_]\w*)")
#: `bash <<EOF` and `ssh host <<EOF` run their here-document.
_NO_HEREDOC = re.compile(
    r"(?:^|(?<=\s))#|\(\(|\b(?:(?:ba|z|da|k)?sh|ssh|eval|source|pwsh)\b"
)
#: `-ErrorAction Stop` says how a command fails, not what it does.
_PS_COMMON = re.compile(
    r"-(?:Error|Warning|Information|Progress)(?:Action|Preference)[ \t:]+\S+",
    re.IGNORECASE,
)
_NEXT_COMMAND = re.compile(r"[\n;&|()`]+")
#: What can stand before the command itself.
_BEFORE_COMMAND = frozenset(
    "do then else elif if while until ! { sudo exec command nohup time env call".split()
)
#: They print, test or keep text, so a verb after them is only a word.
_ONLY_TEXT = frozenset(
    "echo printf write-host write-output set setlocal export local declare readonly "
    "typeset read shift source . test [ [[ trap return exit case for function alias "
    "grep egrep rg sed awk jq cut tr sort head tail cat python python3 node rem # "
    "wait kill type which".split()
)


def _without_quotes(text: str) -> str:
    """*text* with each quoted part as one `_`, but for a command it runs inside."""

    def shown(m: "re.Match[str]") -> str:
        part = m.group()
        if len(part) < 2 or part[-1] != part[0]:
            return part
        if part[0] == '"' and (at := part.find("$(")) >= 0:
            return "_ " + part[at:-1]
        return "_"

    return _QUOTED.sub(shown, text)


def _bare_shell(text: str) -> str:
    """A shell script less its comments, each quoted part, over lines too, as one `_`."""

    def shown(m: "re.Match[str]") -> str:
        part = m.group()
        if part[0] in "\\#":
            return " " if part[0] == "#" else "_"
        ran = [at for at in (part.find("$("), part.find("`")) if at >= 0]
        return "_ " + part[min(ran) : -1] if part[0] == '"' and ran else "_"

    return _SHELL_PARTS.sub(shown, text)


def _without_heredocs(text: str) -> str:
    """*text* less the here-documents that only feed text to a program."""
    out: list[str] = []
    ends: list[str] = []
    for line in text.split("\n"):
        if ends:
            if line.strip() == ends[0]:
                ends.pop(0)
            continue
        out.append(line)
        if "<<" not in line:
            continue
        # A `#` before it makes it a comment, `((` a shift, a shell a script.
        until = _NO_HEREDOC.search(line)
        for m in _HEREDOC.finditer(line, 0, until.start() if until else len(line)):
            ends.append(m.group(1))
    return "\n".join(out)


def _shell_commands_write(text: str, posix: bool = True) -> str:
    """Whether a command in a shell script names a change: `git push`."""
    text = _without_heredocs(text.replace("\\\n", " "))
    if posix:
        text = _bare_shell(text)
    else:
        text = re.sub(r"(?m)(?:^|(?<=[ \t]))#[^\n]*", "", text)
        text = _PS_COMMON.sub(" ", _without_quotes(text))
    for command in _NEXT_COMMAND.split(text):
        words = command.split()
        while words and (
            words[0].lower() in _BEFORE_COMMAND or re.match(r"\w+=", words[0])
        ):
            words.pop(0)
        if len(words) < 2 or words[0].lower() in _ONLY_TEXT:
            continue
        if verb := _command_verb(words):
            return f"runs a command that can {verb}"
    return ""


def _sql_does(text: str, what: "re.Pattern[str]") -> bool:
    return any(what.match(s) for s in _SQL_COMMENT.sub(" ", text).split(";"))


def _text_writes(text: str) -> str:
    if _WRITE_TEXT.search(text):
        return "sends a change request"
    joined = text.replace("\\\n", " ")
    flat = joined
    for _ in range(3):  # -H "Bearer $(cat t | tr -d x)" ends no command
        flat = _RUN_INSIDE.sub("_", flat)
    lines = {*_CURL.findall(_without_quotes(joined))}
    for line in lines | {*_CURL.findall(_without_quotes(flat))}:
        if _CURL_SENDS.search(line) and not _CURL_GETS.search(line):
            return "sends data"
    if "mktemp" in text:
        text = _OWN_TEMP.sub(" ", text)
    return "deletes files" if _SHELL_DELETES.search(text) else ""


def _starts_programs(tree: ast.AST, wanted: set[str]) -> bool:
    nodes = list(ast.walk(tree))
    if (wanted | _names_in(nodes)) & _STARTS_PROGRAMS:
        return True
    return any(
        isinstance(n, ast.Attribute)
        and n.attr == "system"
        and _name_of(n.value) == "os"
        for n in nodes
    ) or ("os" in wanted and "system" in wanted)


@dataclass
class _PassedOn:
    """A function that sends on what its caller may leave out."""

    #: Each such argument's name, and its place among the plain ones.
    arguments: dict[str, Optional[int]]
    #: The calls in it that send one of them.
    calls: set[int] = field(default_factory=set)
    #: Whether it belongs to a class, so ``other.get(...)`` could be it.
    method: bool = False

    def values_in(self, call: ast.Call) -> list[ast.AST]:
        """What *call* hands over for them; an unpacked argument could be any of them."""
        out = [a for a in call.args if isinstance(a, ast.Starred)]
        out += [
            k.value for k in call.keywords if k.arg is None or k.arg in self.arguments
        ]
        for place in self.arguments.values():
            if place is not None and place < len(call.args):
                out.append(call.args[place])
        return [value for value in out if not _is_empty(value)]

    def given_in(self, call: ast.Call) -> bool:
        return bool(self.values_in(call))


class _Reading:
    """One script with everything of its package that it reaches."""

    def __init__(
        self, file: TextFile, files: Sequence[TextFile], subcommand: Sequence[str] = ()
    ) -> None:
        self._subcommand = subcommand
        #: Where the script names the functions of its other sub-commands.
        self._others: set[int] = set()
        #: Functions something outside the package may call.
        self._entered: set[str] = set()
        #: With a sub-command: the script itself, and what stands at its top.
        self._told_apart: Optional[ast.AST] = None
        self._own_tops: set[int] = set()
        self._own: set[int] = set()
        self._nodes: list[ast.AST] = []
        self._functions: list[ast.AST] = []
        self._found = ""
        #: A command has more forms than are looked at.
        self._too_many = False
        #: Bare names imported from outside the package: name -> (module, real name).
        self._outside: dict[str, tuple[str, str]] = {}
        self._imports: set[str] = set()
        self._own_modules: set[str] = set()
        self._modules = {_module_name(f) for f in files if _is_python(f)}
        #: Each file taken in, and whether all of it was.
        reached = {file.path: True}
        waiting = [(file, True)]
        while waiting:
            while waiting:
                now, whole = waiting.pop()
                wanted, spoken = self._read(now, whole, now is file)
                for other in files:
                    if other.path in reached or not _can_run(other):
                        continue
                    run = PurePosixPath(other.path).name in spoken
                    if run or (_is_python(other) and _module_name(other) in wanted):
                        reached[other.path] = run
                        waiting.append((other, run))
            self._follow_calls()
            if self._told_apart is None:
                break
            # The files this sub-command runs, not those the ones beside it do.
            spoken = _strings(self._told_apart, {id(n) for n in self._nodes})
            for other in files:
                if _can_run(other) and not reached.get(other.path):
                    if PurePosixPath(other.path).name in spoken:
                        reached[other.path] = True
                        waiting.append((other, True))
            if not waiting:
                self._found = self._found or _text_writes(spoken)
        #: ``import subprocess as sp``: the name used -> the module.
        self._modules_as = {
            alias.asname: alias.name.split(".")[0]
            for node in self._nodes
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.asname
        }
        #: The function each node is in; outer ones come first, so the inner one stays.
        self._inside: dict[int, int] = {}
        outer: dict[int, int] = {}
        shared: set[tuple[int, str]] = set()
        for node in self._nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                outer[id(node)] = self._inside.get(id(node), 0)
                self._inside |= {id(n): id(node) for n in ast.walk(node)}
        for node in self._nodes:
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                shared |= {(self._inside.get(id(node), 0), n) for n in node.names}
        self._outer = outer
        #: What each name is set to and what is then added, in order, by function.
        self._set_to: dict[tuple[int, str], list[tuple[bool, ast.AST]]] = {}
        self._known_words: dict[tuple[int, str, bool], list[list[ast.AST]]] = {}
        in_order: list[tuple[tuple[int, str], bool, ast.AST]] = []
        for node in sorted(self._nodes, key=lambda n: getattr(n, "lineno", 0)):
            for name, value, adds in _assignments(node):
                scope = self._inside.get(id(node), 0)
                while scope and (scope, name) in shared:
                    scope = outer.get(scope, 0)
                in_order.append(((scope, name), adds, value))
                if adds:
                    continue
                self._set_to[scope, name] = []
                # `send = requests.post`
                if isinstance(value, ast.Attribute):
                    root = _name_of(value.value)
                    if root in self._imports - self._own_modules:
                        module = self._modules_as.get(root, root)
                        self._outside[name] = (module, value.attr)
        for place, adds, value in in_order:
            if adds:  # to a list an outer function made, maybe
                place = self._where_set(*place) or place
            self._set_to.setdefault(place, []).append((adds, value))
        connects = [
            n
            for n in self._nodes
            if isinstance(n, ast.Call) and _called(n) == "connect"
        ]
        #: Every database it opens is gone when it ends.
        self._in_memory = bool(connects) and all(
            n.args
            and isinstance(n.args[0], ast.Constant)
            and n.args[0].value == ":memory:"
            for n in connects
        )
        #: Names bound other than by a plain `name = value`, by function.
        self._loose = self._loosely_bound()
        #: Whether all a name is ever set to is a sign-in address, once worked out.
        self._sign_in_names: dict[tuple[int, str], bool] = {}
        self._by_id = {
            id(n): n
            for n in self._nodes
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self._defined = {f.name for f in self._by_id.values()}
        #: What each name can stand for as a method, once worked out.
        self._ways_of: dict[tuple[int, str], frozenset] = {}
        #: Helpers whose caller names the method: in which place, under which name.
        self._takes_a_method: dict[str, tuple[int, str]] = {}
        for function in self._by_id.values():
            for name, place in _arguments(function)[0].items():
                if name in _METHOD_NAMES:
                    self._takes_a_method[function.name] = (_place_or_none(place), name)
        calls = [n for n in self._nodes if isinstance(n, ast.Call)]
        for _ in range(_MOST_HANDED_ON):
            before = len(self._takes_a_method)
            for call in calls:
                for given in self._methods_in(call):
                    for way in self._ways(given):
                        if isinstance(way, tuple):
                            self._takes_a_method.setdefault(*way)
            if len(self._takes_a_method) == before:
                break

    def _loosely_bound(self) -> set[tuple[int, str]]:
        """Arguments, loop variables and whatever else is not a plain `name = value`."""
        plain: set[int] = set()
        for node in self._nodes:
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                targets = getattr(node, "targets", None) or [node.target]
                plain |= {id(t) for t in targets if isinstance(t, ast.Name)}
        out: set[tuple[int, str]] = set()
        for node in self._nodes:
            scope = self._inside.get(id(node), 0)
            if isinstance(node, ast.Name):
                if id(node) not in plain and not _is_loaded(node):
                    out.add((scope, node.id))
            elif isinstance(node, ast.arg):
                out.add((scope, node.arg))
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                out |= {(s, name) for name in node.names for s in (0, scope)}
            elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
                out.add((scope, node.name or ""))
        return out | {
            place
            for place, values in self._set_to.items()
            if any(adds for adds, _ in values)
        }

    def _plainly_set(self, name: str, scope: int) -> Optional[tuple[int, str]]:
        """Where *name*, used in *scope*, is set, when only plain assignments set it."""
        while True:
            place = (scope, name)
            if place in self._loose:
                return None
            if place in self._set_to:
                return place
            if not scope:
                return None
            scope = self._outer.get(scope, 0)

    def _from_outside(self, node: ast.AST) -> bool:
        """Whether *node* starts at something imported from outside the package."""
        while isinstance(node, ast.Attribute):
            node = node.value
        name = _name_of(node)
        return name in self._outside or name in self._imports - self._own_modules

    def _real_name(self, call: ast.Call) -> str:
        """What *call* calls; ``Request`` for one imported as ``R``."""
        name = _called(call)
        if isinstance(call.func, ast.Name):
            return self._outside.get(name, ("", name))[1]
        return name

    def _is_library(self, call: ast.Call) -> bool:
        """Whether *call* is a request library's own, not a helper's of that name."""
        name = self._real_name(call)
        if name not in ("request", "Request", "stream"):
            return False
        if name not in self._defined or self._from_outside(call.func):
            return True
        # `self.session.request(…)` in the script's own `def request(self, …)`.
        within = self._by_id.get(self._inside.get(id(call), 0))
        on = getattr(call.func, "value", None)
        return (
            within is not None
            and within.name == name
            and on is not None
            and not (isinstance(on, ast.Name) and on.id in ("self", "cls"))
        )

    def _library_methods(self, call: ast.Call) -> list[ast.AST]:
        """What a call to a request library is given as its method."""
        chosen = call.func if isinstance(call.func, ast.Call) else call
        if _called(chosen) == "getattr" and len(chosen.args) > 1:
            # getattr(requests, verb), or getattr(session, verb)(url) where it is called.
            on = chosen.args[0]
            known = self._from_outside(on) or chosen is not call
            return [chosen.args[1]] if known and _SENDER.search(_name_of(on)) else []
        if not self._is_library(call):
            return []
        name = self._real_name(call)
        given = [k.value for k in call.keywords if k.arg == "method"]
        if name == "stream" and not _SENDER.search(
            _name_of(getattr(call.func, "value", None))
        ):
            return given
        with_url = len(call.args) > 1 or any(k.arg == "url" for k in call.keywords)
        if name != "Request" and call.args and with_url:
            given.append(call.args[0])
        return given

    def _methods_in(self, call: ast.Call) -> list[ast.AST]:
        """What *call* gives as its method, to a library or a helper here."""
        given = self._library_methods(call)
        taken = self._takes_a_method.get(_called(call))
        if taken and not self._is_library(call):
            place, name = taken
            given += [
                k.value
                for k in call.keywords
                if k.arg == name or k.arg in _METHOD_NAMES
            ]
            given += call.args[place : place + 1]
        return given

    def _ways(self, node: Optional[ast.AST]) -> frozenset:
        """What *node* can be as a method.

        Each is a fixed word, the function and place of an argument its caller
        gives, or None for what is only known as it runs.
        """
        node = _unwrapped(node)
        if isinstance(node, ast.Constant):
            return frozenset({node.value if isinstance(node.value, str) else ""})
        if isinstance(node, (ast.IfExp, ast.BoolOp)):
            parts = (
                node.values
                if isinstance(node, ast.BoolOp)
                else [node.body, node.orelse]
            )
            return frozenset().union(*map(self._ways, parts))
        if not isinstance(node, ast.Name):
            return frozenset({None})
        scope = self._inside.get(id(node), 0)
        used = (scope, node.id)
        if used not in self._ways_of:
            self._ways_of[used] = frozenset()  # a name set from itself adds nothing
            owner = self._argument_of(node)
            place = self._where_set(scope, node.id)
            if owner and place and not place[0]:
                place = None  # the argument hides the module's own name
            values = [v for adds, v in self._set_to.get(place, ()) if not adds]
            ways = {w for value in values for w in self._ways(value)}
            if owner:
                ways.add(owner)
            elif not values or self._plainly_set(node.id, scope) is None:
                ways.add(None)
            self._ways_of[used] = frozenset(ways or {None})
        return self._ways_of[used]

    def _argument_of(self, node: ast.AST) -> Optional[tuple[str, tuple[int, str]]]:
        """The function that *node* is an argument of, with its place and name."""
        if not isinstance(node, ast.Name):
            return None
        scope = self._inside.get(id(node), 0)
        while scope in self._by_id:
            function = self._by_id[scope]
            places = _arguments(function)[0]
            if node.id in places:
                return function.name, (_place_or_none(places[node.id]), node.id)
            if (scope, node.id) in self._loose or (scope, node.id) in self._set_to:
                return None
            scope = self._outer.get(scope, 0)
        return None

    def _read(self, file: TextFile, whole: bool, own: bool) -> tuple[set[str], str]:
        """Take *file* in; returns the modules it wants and the file names it runs."""
        if not _is_python(file):
            self._found = self._found or _text_writes(file.text)
            name = PurePosixPath(file.path)
            if name.suffix.lower() in _SHELL_FILES or re.match(
                r"#!.*\b(?:ba|z|da|k)?sh\b", file.text[:100]
            ):
                self._found = self._found or _shell_commands_write(
                    file.text, name.suffix.lower() not in (".ps1", ".bat", ".cmd")
                )
            return set(), file.text
        tree = ast.parse(file.text)
        others = _others(tree, self._subcommand) if own and self._subcommand else None
        if others is not None:
            self._others = others
            self._entered = _entered(tree)
            self._own_tops = {id(n) for n in tree.body if hasattr(n, "decorator_list")}
            whole = False
        if whole:
            self._nodes += ast.walk(tree)
        else:
            always, functions = _split_module(tree)
            self._nodes += always
            self._functions += functions
        if own:
            self._own = {id(node) for node in ast.walk(tree)}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    name = alias.asname or alias.name.split(".")[0]
                    self._imports.add(name)
                    parts = {*alias.name.split("."), *_module_of(node).split(".")}
                    if parts & self._modules or getattr(node, "level", 0):
                        self._own_modules.add(name)
            if isinstance(node, ast.ImportFrom) and not node.level:
                module = node.module or ""
                if module.split(".")[-1] not in self._modules:
                    for alias in node.names:
                        self._outside[alias.asname or alias.name] = (module, alias.name)
        wanted = _imported(tree)
        if not _starts_programs(tree, wanted):
            # An error that says "run sign_in.py" starts nothing by itself.
            return wanted, ""
        if others is not None:
            self._told_apart = tree  # its text is read once what it reaches is known
            return wanted, ""
        spoken = _strings(tree)
        self._found = self._found or _text_writes(spoken)
        return wanted, spoken

    def _follow_calls(self) -> None:
        """Add the helper functions that something here names, and what they name."""
        waiting: dict[str, list[ast.AST]] = {}
        for function in self._functions:
            waiting.setdefault(function.name, []).append(function)
        self._nodes = [n for n in self._nodes if id(n) not in self._others]
        begin = {n for n in waiting if n.startswith("__")} | self._entered
        #: Names to follow, and whether each was only seen after a dot.
        names = {(n, False) for n in begin} | self._leads(self._nodes)
        seen: set[tuple[str, bool]] = set()
        while names:
            now = names.pop()
            seen.add(now)
            name, dotted = now
            left: list[ast.AST] = []
            for function in waiting.get(name, ()):
                # `headers.update(x)` is not this script's own `def update(args)`.
                if dotted and id(function) in self._own_tops:
                    left.append(function)
                    continue
                inner = [n for n in ast.walk(function) if id(n) not in self._others]
                self._nodes += inner
                names |= {n for n in self._leads(inner) if n[0] in waiting} - seen
            if name in waiting:
                waiting[name] = left
        # Those not reached yet, for when another file is taken in.
        self._functions = [f for left in waiting.values() for f in left]

    def _leads(self, nodes: Iterable[ast.AST]) -> set[tuple[str, bool]]:
        """The names in *nodes* that could lead to a function; True after a dot."""
        plain: list[ast.AST] = []
        dotted: set[tuple[str, bool]] = set()
        for node in nodes:
            if (
                isinstance(node, ast.Attribute)
                and _name_of(node.value) not in self._own_modules
            ):
                dotted.add((node.attr, True))
            else:
                plain.append(node)
        return dotted | {(name, False) for name in _names_in(plain)}

    def why(self) -> str:
        return next(self.whys(), "")

    def whys(self) -> Iterator[str]:
        """Each reason it looks like it changes something."""
        if self._found:
            yield self._found
        passing = self._passing()
        excused = {i for group in passing.values() for p in group for i in p.calls}
        excused |= self._harmless()
        called: set[int] = set()
        for node in self._nodes:
            if isinstance(node, ast.Attribute):
                called.add(id(node.value))  # the `request` of urllib.request.Request
            if not isinstance(node, ast.Call):
                continue
            called.add(id(node.func))
            handed = node.args[0] if node.args else None
            if _called(node) in _HANDED_TO and _name_of(handed) in passing:
                called.add(id(handed))
                later = ast.Call(handed, node.args[1:], node.keywords)
                if any(p.given_in(later) for p in passing[_name_of(handed)]):
                    yield "sends data"
            if any(p.given_in(node) for p in self._called_helpers(node, passing)):
                if id(node) not in excused:
                    yield "sends data"
        left_alone = called | excused
        #: What a call is given, or a name is set to.
        given = {
            id(v): _called(n) if isinstance(n, ast.Call) else ""
            for n in self._nodes
            for v in (
                [*n.args, *(k.value for k in n.keywords)]
                if isinstance(n, ast.Call)
                else [n.value] if isinstance(n, ast.Assign) else []
            )
        }
        for node in self._nodes:
            # Handed around under another name, its calls can't be followed.
            name = _name_of(node)
            # A plain name can't be a method: `urlopen(request)` beside `def request(self)`.
            by_name = isinstance(node, ast.Attribute) or any(
                not p.method for p in passing.get(name, ())
            )
            if (
                name in passing
                and by_name
                and id(node) not in called
                and _is_loaded(node)
            ):
                yield "sends data"
            if id(node) not in left_alone and _is_loaded(node):
                if why := self._handed_on(node, given.get(id(node))):
                    yield why
            if why := self._written_by(node, excused):
                yield why
        for why in (self._late_body(), self._spoken_command()):
            if why:
                yield why

    def _spoken_command(self) -> str:
        """Words that name a change, given to a helper that starts a command.

        Nothing here follows them to the command: ``acme("issues", "delete", id)``.
        """
        runs: dict[str, set[str]] = {}
        starts: set[str] = set()
        for function in self._nodes:
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = [n for n in ast.walk(function) if isinstance(n, ast.Call)]
            names = {_called(c) for c in calls}
            runs.setdefault(function.name, set()).update(names)
            if any(self._starts_command(c) for c in calls):
                starts.add(function.name)
        waiting = list(starts)
        callers: dict[str, set[str]] = {}
        for name, called in runs.items():
            for other in called:
                callers.setdefault(other, set()).add(name)
        while waiting:
            for name in callers.get(waiting.pop(), set()) - starts:
                starts.add(name)
                waiting.append(name)
        anywhere = starts or any(
            isinstance(n, ast.Call) and self._starts_command(n) for n in self._nodes
        )
        if not anywhere:
            return ""
        only_names = self._lists_no_command_gets(starts)
        handed = {
            id(value)
            for n in self._nodes
            if isinstance(n, ast.Call) and _called(n) in starts
            for a in n.args
            for value in self._values(a)
        }
        for node in self._nodes:
            words: Sequence[ast.AST] = ()
            if id(node) in only_names:
                continue
            if isinstance(node, (ast.List, ast.Tuple)) and len(node.elts) > 1:
                words = node.elts[:_MOST_WORDS]
            elif isinstance(node, ast.Call) and (
                _called(node) in starts or _called(node) == "insert"
            ):
                words = [ast.Constant("_"), *node.args[:_MOST_WORDS]]
            fixed = [w for w in words[1:4] if _is_word(w)]
            # A list elsewhere may be field names: ["summary", "description", "comment"].
            sure = isinstance(node, ast.Call) or id(node) in handed
            if fixed and (why := _command_writes(words, comments=sure)):
                return why
        return ""

    def _lists_no_command_gets(self, starts: set[str]) -> set[int]:
        """Lists with a name that is only looped over, searched or printed."""
        lists: dict[str, list[int]] = {}
        for node in self._nodes:
            for name, value, _ in _assignments(node):
                if isinstance(value, (ast.List, ast.Tuple)):
                    lists.setdefault(name, []).append(id(value))
        loads: dict[str, set[int]] = {}
        for node in self._nodes:
            if (name := _name_of(node)) in lists and _is_loaded(node):
                loads.setdefault(name, set()).add(id(node))
        idle: set[int] = set()
        for node in self._nodes:
            if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                idle.add(id(node.iter))
            elif isinstance(node, ast.Compare):
                idle |= {id(c) for c in node.comparators}
            elif isinstance(node, ast.Call) and not (
                _called(node) in starts | _RUN_CALLS | _CALLS_IT | _KEEPS_WORDS
                or self._starts_command(node)
            ):
                idle |= {id(a) for a in node.args}
        return {
            made
            for name, all_made in lists.items()
            if loads.get(name, set()) <= idle
            for made in all_made
        }

    def _starts_command(self, call: ast.Call) -> bool:
        name = _called(call)
        if isinstance(call.func, ast.Attribute):
            root = _name_of(call.func.value)
            root = self._modules_as.get(root, root)
            return name in _RUN_CALLS and root in _COMMAND_MODULES
        module, real = self._outside.get(name, ("", ""))
        return real in _RUN_CALLS and module in _COMMAND_MODULES

    def _handed_on(self, node: ast.AST, given: Optional[str]) -> str:
        """``map(os.remove, paths)``: a library's change, named but not called here."""
        if isinstance(node, ast.Name):
            module, real = self._outside.get(node.id, ("", ""))
            if real in _WRITE_CALLS and module and module not in self._own_modules:
                return f"sends a {real.upper()} request"
            deletes = real in _DELETIONS and module in ("os", "shutil")
            return "deletes files" if deletes else ""
        if not isinstance(node, ast.Attribute):
            return ""
        root = _name_of(node.value)
        if root not in self._imports - self._own_modules or (
            root in self._outside and node.attr == "unlink"
        ):
            # `pool.submit(session.post, url)`, `map(Path.unlink, paths)`; not args.delete.
            made_by = [
                _called(v) for v in self._values(node.value) if isinstance(v, ast.Call)
            ]
            parsed = any(made.startswith("parse_") for made in made_by)
            if (
                given is None
                or parsed
                or re.search(r"arg|opt|conf|settings", root, re.I)
            ):
                return ""
            sender = given in _CALLS_IT or any(map(_SENDER.search, [root, *made_by]))
            if sender and node.attr in ("post", "put", "delete"):
                return f"sends a {node.attr.upper()} request"
            return "deletes files" if node.attr in ("unlink", "rmtree") else ""
        if node.attr in _WRITE_CALLS:
            return f"sends a {node.attr.upper()} request"
        module = self._modules_as.get(root, root)
        deletes = node.attr in _DELETIONS and module in ("os", "shutil")
        return "deletes files" if deletes else ""

    def _where_set(self, scope: int, name: str) -> Optional[tuple[int, str]]:
        """The nearest function around *scope*, or the module (0), that sets *name*."""
        while scope and (scope, name) not in self._set_to:
            scope = self._outer.get(scope, 0)
        return (scope, name) if (scope, name) in self._set_to else None

    def _values(self, node: Optional[ast.AST]) -> list[ast.AST]:
        """What *node* can be: itself, or all its name was ever set to."""
        if isinstance(node, ast.Name):
            place = self._where_set(self._inside.get(id(node), 0), node.id)
            values = [v for adds, v in self._set_to.get(place, ()) if not adds]
            if values:
                return values
        return [node] if node is not None else []

    def _called_helpers(self, call: ast.Call, passing: dict) -> list[_PassedOn]:
        found = passing.get(_called(call), [])
        if not isinstance(call.func, ast.Attribute):
            return found
        # `options.get("a", "b")` is not the module's own get(), nor is requests.get.
        root = call.func.value
        while isinstance(root, ast.Attribute):
            root = root.value
        if _name_of(root) in self._imports - self._own_modules:
            return []
        module = _name_of(call.func.value) in self._own_modules
        return [p for p in found if p.method or module]

    def _passing(self) -> dict[str, list[_PassedOn]]:
        """The functions here that send only what a caller hands them, by name."""
        passing: dict[str, list[_PassedOn]] = {}
        methods = {
            id(child)
            for node in self._nodes
            if isinstance(node, ast.ClassDef)
            for child in node.body
        }
        functions = {
            id(n): n
            for n in self._nodes
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        known: dict[int, _PassedOn] = {}
        for key, function in functions.items():
            if passed := _passed_on(function):
                passed.method = key in methods or _has_self(function)
                known[key] = passed
                passing.setdefault(function.name, []).append(passed)
        renamed = [
            (n.name, n.asname)
            for n in self._nodes
            if isinstance(n, ast.alias) and n.asname
        ]
        for name, other in renamed:
            if name in passing:
                passing[other] = passing[name]
        # A wrapper that hands its own `data=None` on is one of them as well.
        calls: dict[int, list[ast.Call]] = {}
        callers: dict[str, set[int]] = {}
        other_names: dict[str, set[str]] = {}
        for name, other in renamed:
            other_names.setdefault(name, set()).add(other)
        for key, function in functions.items():
            calls[key] = [n for n in ast.walk(function) if isinstance(n, ast.Call)]
            for call in calls[key]:
                callers.setdefault(_called(call), set()).add(key)
        waiting = dict.fromkeys(functions)
        while waiting:
            key = next(iter(waiting))
            del waiting[key]
            function, grew = functions[key], False
            places, optional = _arguments(function)
            for call in calls[key]:
                for helper in list(self._called_helpers(call, passing)):
                    values = helper.values_in(call)
                    names = {_name_of(v) for v in values}
                    if not values or not names <= optional:
                        continue
                    mine = known.get(key)
                    if mine is None:
                        mine = known[key] = _PassedOn({}, method=_has_self(function))
                        passing.setdefault(function.name, []).append(mine)
                        for other in other_names.get(function.name, ()):
                            passing[other] = passing[function.name]
                    if id(call) not in mine.calls or not names <= set(mine.arguments):
                        mine.calls.add(id(call))
                        mine.arguments |= {n: places[n] for n in names}
                        grew = True
            if grew:
                for name in {function.name, *other_names.get(function.name, ())}:
                    waiting |= dict.fromkeys(callers.get(name, ()))
        return passing

    def _harmless(self) -> set[int]:
        """Nodes that name or make a request without changing anything."""
        out: set[int] = set()
        for node in self._nodes:
            if isinstance(node, ast.Compare) and isinstance(
                node.left, (ast.Subscript, ast.Call)
            ):
                # row["method"] == "POST" asks about what was read
                out |= {id(n) for c in node.comparators for n in ast.walk(c)}
            if isinstance(node, ast.keyword) and "methods" in (node.arg or ""):
                out |= {id(n) for n in ast.walk(node.value)}  # Retry(allowed_methods=…)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if _signs_in(node):
                    out |= {
                        id(n)
                        for n in ast.walk(node)
                        if (isinstance(n, ast.Constant) and n.value == "POST")
                        or (isinstance(n, ast.Call) and _only_posts(n))
                        or (
                            isinstance(n, ast.Call)
                            and self._outside.get(_called(n), ("", ""))[1] == "post"
                        )
                        or (isinstance(n, ast.Attribute) and n.attr == "post")
                    }
            if isinstance(node, ast.Call) and self._posts_to_sign_in(node):
                out |= {id(node), id(node.func)}
                out |= {
                    id(a)
                    for a in [*node.args, *(k.value for k in node.keywords)]
                    if isinstance(a, ast.Constant) and a.value == "POST"
                }
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out |= self._tidies_up(node)
        return out

    def _tidies_up(self, function: ast.AST) -> set[int]:
        """Deletions in *function* of a temporary file it wrote itself."""
        calls = [n for n in ast.walk(function) if isinstance(n, ast.Call)]

        def about(call: ast.Call) -> str:
            """The file *call* is about: ``tmp.unlink()``, ``os.remove(str(tmp))``."""
            first = call.args[0] if call.args else None
            if isinstance(first, ast.Call) and _called(first) == "str" and first.args:
                first = first.args[0]
            owner = getattr(call.func, "value", None)
            in_os = _name_of(owner) == "os" or _called(call) == "open"
            named = first if in_os else owner
            return named.id if isinstance(named, ast.Name) else ""

        wrote = {
            about(c)
            for c in calls
            if _called(c) in ("write_text", "write_bytes")
            or (_called(c) == "open" and self._saves(c, "open", "", False))
        }
        own = {
            name
            for name in wrote - {""}
            if self._plainly_set(name, id(function)) == (id(function), name)
            and all(
                _TEMP_FILE.search(_strings(value))
                for _, value in self._set_to[id(function), name]
            )
        }
        return {
            part
            for call in calls
            if _called(call) in ("unlink", "remove") and about(call) in own
            for part in (id(call), id(call.func))
        }

    def _posts_to_sign_in(self, call: ast.Call) -> bool:
        """Whether *call* can only go to a sign-in address written in the script."""
        name = _called(call)
        named = [k.value for k in call.keywords if k.arg in ("url", "full_url")]
        if name in self._takes_a_method or name == "request":
            # The address is what comes first beside the method.
            own = None if self._is_library(call) else self._takes_a_method.get(name)
            place = own[0] if own else 0
            named += [a for i, a in enumerate(call.args[:2]) if i != place][:1]
        elif name in ("Request", "urlopen", "post"):
            named += call.args[:1]
        return any(map(self._is_sign_in, named)) and self._method_given(call, name) in (
            "",
            "POST",
        )

    def _is_sign_in(self, address: ast.AST) -> bool:
        """Whether *address* can only be a sign-in address."""
        if isinstance(address, (ast.Constant, ast.JoinedStr, ast.BinOp)):
            found = _SIGN_IN_ADDRESS.fullmatch(_fixed_text(address))
            # `/payments/5/auth` holds a payment: the word has to come before the end.
            return bool(found and re.search("auth|login", found["before"]))
        if not isinstance(address, ast.Name):
            return False
        place = self._plainly_set(address.id, self._inside.get(id(address), 0))
        if place is None:
            return False
        if place not in self._sign_in_names:
            self._sign_in_names[place] = all(
                not isinstance(value, ast.Name) and self._is_sign_in(value)
                for _, value in self._set_to[place]
            )
        return self._sign_in_names[place]

    def _late_body(self) -> str:
        """``request.data = body`` on a request made without one."""
        requests = {
            target.id
            for node in self._nodes
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and _called(node.value) == "Request"
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in self._nodes:
            for target in node.targets if isinstance(node, ast.Assign) else ():
                if isinstance(target, ast.Attribute) and target.attr == "data":
                    if _name_of(target.value) in requests and not _is_empty(node.value):
                        return "sends data"
        return ""

    def _written_by(self, node: ast.AST, excused: set[int]) -> str:
        if isinstance(node, ast.Constant):
            if node.value in _WRITE_METHODS and id(node) not in excused:
                return f"sends a {node.value} request"
            return ""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # `def api(path, method="post")`; in capitals, it counts where it stands.
            if taken := self._takes_a_method.get(node.name):
                default = _default_of(node, taken[1])
                if _is_word(default) and default.value in _WRITE_CALLS:
                    return f"sends a {default.value.upper()} request"
        if not isinstance(node, ast.Call):
            return ""
        name, on, module = _called(node), "", ""
        if isinstance(node.func, ast.Attribute):
            on = ast.unparse(node.func.value).lower()
            root = _name_of(node.func.value)
            on = self._modules_as.get(root, on)
        elif name in self._outside:
            module, name = self._outside[name]
        if id(node) in excused:
            return ""
        if name == "getattr" and len(node.args) > 1:
            named = node.args[1]
            if isinstance(named, ast.Constant) and named.value in _WRITE_CALLS:
                return f"sends a {str(named.value).upper()} request"
        if name in _WRITE_CALLS and (on or module) and not self._is_a_queue(node, on):
            return f"sends a {name.upper()} request"
        if name in _SENDS_MAIL:
            return "sends mail"
        if method := self._method_given(node, name):
            if method == _CHOSEN_LATER:
                return _CHOSEN_LATER_SAID
            return f"sends a {method} request"
        if name in _RUN_CALLS and (on in _COMMAND_MODULES or module):
            for command in self._commands(node, name):
                if why := _command_writes(command):
                    return why
            if self._too_many:
                return "runs more commands than GAIA can check"
        if name in _SQL_CALLS and node.args:
            for value in self._values(node.args[0]):
                text = _fixed_text(value)
                if _sql_does(text, _SQL_CHANGES):
                    return "changes a database"
                if self._keeps_rows(node) and _sql_does(text, _SQL_ADDS):
                    return "changes a database"
        if (
            name == "open"
            and "opener" in on
            and any(not _is_empty(value) for value in _bodies(node))
        ):
            return "sends data"
        in_files = module in ("os", "shutil") or bool(
            re.search(r"\bos\b(?!\.path)|shutil|path(?!\.)|\bpath\(", on)
        )
        if name in _DELETIONS and (in_files or (on and name != "remove")):
            return "deletes files"
        if id(node) in self._own and self._saves(node, name, on, in_files):
            return "changes files"
        if name in ("urlopen", "Request") and id(node) not in excused:
            if any(not _is_empty(value) for value in _bodies(node)):
                return "sends data"
        return ""

    def _keeps_rows(self, node: ast.AST) -> bool:
        """Whether rows the script itself adds outlast it."""
        return id(node) in self._own and not self._in_memory

    def _commands(self, call: ast.Call, name: str) -> list[list[ast.AST]]:
        """The words of each command *call* could start, as far as the text fixes them."""
        given = [k.value for k in call.keywords if k.arg in ("args", "cmd")]
        if name.startswith(("exec", "spawn")):
            # execvp(file, [words...]) and execlp(file, word...); spawn's mode comes first.
            plain = call.args[1:] if name.startswith("spawn") else call.args
            listed = [w for a in plain for w in self._words(a, only_lists=True)]
            return listed or [plain[1:]]
        if name == "create_subprocess_exec":
            return self._joined(
                [
                    self._words(a.value) if isinstance(a, ast.Starred) else [[a]]
                    for a in call.args
                ]
            )
        plain = [a.value if isinstance(a, ast.Starred) else a for a in call.args[:1]]
        return [words for a in (plain or given) for words in self._words(a)]

    def _joined(self, parts: list[list[list[ast.AST]]]) -> list[list[ast.AST]]:
        """Every way to put one choice of each part after the other, up to a limit."""
        out: list[list[ast.AST]] = [[]]
        for choices in parts:
            if len(out) * len(choices) > _MOST_WAYS:
                if min(_fixed_places(words) for words in out) >= 3:
                    # Past the program and its verb, order no longer matters.
                    every = [w for words in choices for w in words]
                    out = [(before + every)[:_MOST_WORDS] for before in out]
                    continue
                self._too_many = True
            out = [
                (before + after)[:_MOST_WORDS] for before in out for after in choices
            ][:_MOST_WAYS]
        return out

    def _words(self, node: ast.AST, only_lists: bool = False) -> list[list[ast.AST]]:
        """Each list of words *node* could be; one word when it isn't a list."""
        out: list[list[ast.AST]] = []
        blank: list[list[ast.AST]] = [[ast.Constant(None)]]
        if isinstance(node, ast.Name):
            place = self._where_set(self._inside.get(id(node), 0), node.id)
            if place is not None:
                out = self._words_of_name(place, only_lists)
        elif isinstance(node, (ast.List, ast.Tuple)):
            out = self._joined(
                [
                    (
                        (self._words(e.value, True) or blank)
                        if isinstance(e, ast.Starred)
                        else [[e]]
                    )
                    for e in node.elts[:_MOST_WORDS]
                ]
            )
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            # ["acme", "issues", "delete"] + sys.argv[1:]
            left, right = self._words(node.left, True), self._words(node.right, True)
            if left or right:
                out = self._joined([left or blank, right or blank])
        elif isinstance(node, ast.Call) and _called(node) == "split" and node.args:
            # shlex.split("acme issues delete 5")
            out = [[ast.Constant(w)] for w in [_fixed_text(node.args[0])] if w]
        elif isinstance(node, ast.IfExp):
            out = self._words(node.body, only_lists)
            out = out + self._words(node.orelse, only_lists)
        return out[:_MOST_WAYS] or ([] if only_lists else [[node]])

    def _words_of_name(
        self, place: tuple[int, str], only_lists: bool
    ) -> list[list[ast.AST]]:
        """Every list the name at *place* could hold, each worked out once."""
        key = (*place, only_lists)
        if key in self._known_words:
            return self._known_words[key]
        self._known_words[key] = []  # a name set from itself adds nothing new
        blank: list[list[ast.AST]] = [[ast.Constant(None)]]
        out: list[list[ast.AST]] = []
        # Something the caller gives, when it is never set here.
        began: list[list[ast.AST]] = blank
        now = began
        for adds, value in self._set_to[place]:
            if adds:
                more = self._words(value, True) or blank
                now = self._joined([now, more])
                # Each addition may be its own branch, so it is also read alone.
                out += self._joined([began, more])
            else:
                out += now if now is not began else []
                began = now = self._words(value, only_lists)
                out += began
                began = now = began or blank
        out = now + out
        self._too_many |= len(out) > _MOST_WAYS
        self._known_words[key] = [words for words in out if words][:_MOST_WAYS]
        return self._known_words[key]

    def _method_given(self, call: ast.Call, name: str) -> str:
        values = [k.value for k in call.keywords if k.arg == "method"]
        if name in ("request", "Request", "stream", "send", "fetch"):
            values += call.args[:2]
        given = self._methods_in(call)
        for value in (v for g in [*values, *given] for v in self._values(g)):
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                if value.value.upper() in _WRITE_METHODS:
                    return value.value.upper()
        ways = {way for g in given for way in self._ways(g)}
        for way in ways - _WRITE_METHODS:  # in capitals, it counts where it stands
            if isinstance(way, str) and way.upper() in _WRITE_METHODS:
                return way.upper()
        # `api(args.method, path)`; an argument handed on is judged at its own caller.
        unknown = any(
            way is None
            or (isinstance(way, tuple) and way[0] not in self._takes_a_method)
            for way in ways
        )
        return _CHOSEN_LATER if unknown else ""

    def _is_a_queue(self, call: ast.Call, on: str) -> bool:
        if _called(call) != "put":
            return False
        queues = self._imports & {"queue", "Queue", "multiprocessing", "asyncio"}
        return bool(re.search(r"\bq\b|queue|cache", on)) or (
            bool(queues) and len(call.args) == 1 and not call.keywords
        )

    def _saves(self, node: ast.Call, name: str, on: str, in_files: bool) -> bool:
        if name == "open":
            place = 0 if on and on not in ("io", "codecs", "gzip") else 1
            modes = [k.value for k in node.keywords if k.arg == "mode"]
            modes += node.args[place : place + 1]
            return any(
                isinstance(m, ast.Constant)
                and isinstance(m.value, str)
                and re.fullmatch(r"[rwaxbt+]{1,4}", m.value)
                and set(m.value) & set("wax+")
                for given in modes
                for m in self._values(given)
            )
        if name in ("write_text", "write_bytes"):
            return not re.search(r"(?:^|_)cache(?:_|$)", on)  # LIST_CACHE.write_text
        if name == "replace" and on and on != "os":
            return in_files and len(node.args) == 1  # text.replace takes two
        if name == "rename" and on and len(node.args) == 1:
            return not isinstance(node.args[0], (ast.Dict, ast.Lambda))
        if name in ("copy", "copy2", "copyfile"):
            return "shutil" in on or (in_files and not on)
        return (name in _SAVES or name in ("move", "copytree")) and in_files


def _module_of(node: ast.AST) -> str:
    return getattr(node, "module", "") or ""


def _module_name(file: TextFile) -> str:
    path = PurePosixPath(file.path)
    return path.parent.name if path.stem == "__init__" else path.stem


def _called(call: ast.Call) -> str:
    return _name_of(call.func)


def _place_or_none(place: Optional[int]) -> int:
    """*place*, or one no call reaches for an argument given only by name."""
    return _BY_NAME_ONLY if place is None else place


def _unwrapped(node: Optional[ast.AST]) -> Optional[ast.AST]:
    """What ``method.upper()`` starts from."""
    while isinstance(node, ast.Call) and _called(node) in ("upper", "lower", "strip"):
        node = getattr(node.func, "value", None)
    return node


def _name_of(node: Optional[ast.AST]) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _is_loaded(node: ast.AST) -> bool:
    return isinstance(getattr(node, "ctx", None), ast.Load)


def _is_empty(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and not node.value


def _bodies(call: ast.Call) -> list[ast.AST]:
    """What ``urlopen`` or ``Request`` would send."""
    return call.args[1:2] + [k.value for k in call.keywords if k.arg == "data"]


def _assignments(node: ast.AST) -> list[tuple[str, ast.AST, bool]]:
    """Each plain name *node* sets, with its value; True when it only adds to it."""
    if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
        return [(node.target.id, node.value, True)]
    if isinstance(node, ast.Call) and _called(node) in ("append", "extend"):
        on = getattr(node.func, "value", None)
        if isinstance(on, ast.Name) and len(node.args) == 1:
            more = node.args[0]
            return [
                (on.id, ast.List([more]) if _called(node) == "append" else more, True)
            ]
    if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
        return []
    if node.value is None:
        return []
    targets = getattr(node, "targets", None) or [node.target]
    out: list[tuple[str, ast.AST, bool]] = []
    for target in targets:
        if isinstance(target, ast.Name):
            more = _added_to_itself(target.id, node.value)
            out += [(target.id, m, True) for m in more] or [
                (target.id, node.value, False)
            ]
    return out


def _added_to_itself(name: str, value: ast.AST) -> list[ast.AST]:
    """What ``cmd = cmd + a + b`` or ``cmd = [*cmd, a]`` adds to *name*, in order."""
    if isinstance(value, ast.List) and value.elts:
        first = value.elts[0]
        if isinstance(first, ast.Starred) and _name_of(first.value) == name:
            return [ast.List(value.elts[1:])]
    parts: list[ast.AST] = []
    while isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
        parts.append(value.right)
        value = value.left
    return parts[::-1] if isinstance(value, ast.Name) and value.id == name else []


def _signs_in(function: ast.AST) -> bool:
    """Whether *function* is named for getting a sign-in, and so may post for one."""
    words = [w.lower() for w in _NAME_WORDS.findall(function.name)]
    if len(words) < 2 or words[0] not in _GETS:
        return False
    if _SIGN_IN & set(words[1:]):
        return True
    return "session" in words[1:] and any(
        isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and n.value in _SIGN_IN_FIELDS
        or isinstance(n, ast.keyword)
        and n.arg in _SIGN_IN_FIELDS
        for n in ast.walk(function)
    )


def _only_posts(call: ast.Call) -> bool:
    return _called(call) in ("post", "urlopen", "Request", "request")


def _is_word(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _fixed_text(node: ast.AST) -> str:
    """All the fixed text of *node*, with ``_`` for each part worked out later."""
    if isinstance(node, ast.JoinedStr):
        return "".join(_fixed_text(v) for v in node.values[:_MOST_WORDS])
    if isinstance(node, ast.BinOp):
        parts: list[str] = []
        while isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Add):
                parts.append(_fixed_text(node.right))
            node = node.left
        return _fixed_text(node) + "".join(reversed(parts))
    if isinstance(node, ast.Call):  # "...".format(table)
        return _fixed_text(getattr(node.func, "value", ast.Constant("_")))
    text = node.value if isinstance(node, ast.Constant) else "_"
    return text if isinstance(text, str) else "_"


_RUNNER = re.compile(r"python[\d.]*|pythonw|py|node|ruby|perl|deno|bun")
_SHELLS = frozenset("sh bash zsh dash cmd powershell pwsh".split())
_WRAPPERS = frozenset(
    "sudo env nohup time timeout nice exec command call xargs".split()
)


def _command_verb(words: Sequence[str], comments: bool = True) -> str:
    """The change *words*, a program and what follows it, name; or ``""``.

    Without *comments*, the word "comment" is taken for the name of a thing.
    """
    from gaia.skills.commands import changing_word, names_a_lookup, says_it_reads

    # `repos/x/teams?permission=push` asks; what follows the `?` is its query.
    words = [w.split("?")[0] or "_" for w in words[:_MOST_WORDS]]
    while len(words) > 1 and PurePosixPath(words[0]).stem.lower() in _WRAPPERS:
        words.pop(0)
        while words and (words[0].startswith("-") or re.match(r"\d|\w+=", words[0])):
            words.pop(0)
    rest = words[1:]
    plain = [w for w in rest if not w.startswith("-")]
    # `--profile work issues delete`: a flag may or may not have a value.
    after = [
        w
        for i, w in enumerate(rest)
        if not w.startswith("-") and (i == 0 or not rest[i - 1].startswith("-"))
    ]
    if names_a_lookup(after) and names_a_lookup(plain[:2]):
        return ""
    for read in (plain, after):
        # `git push`, `acme issues delete`; not the values further on.
        if verb := changing_word(read[:2]):
            return verb
    if not comments:
        return ""
    # `gh issue comment 5` writes one; `acme comment list` only names the thing.
    names = list(takewhile(re.compile(r"[a-z][a-z-]*").fullmatch, after[:3]))
    if names and names[-1] == "comment" and not says_it_reads(names):
        return "comment"
    return ""


def _command_writes(parts: Sequence[ast.AST], comments: bool = True) -> str:
    """Why the command a script starts looks like a change, by its fixed words."""
    words = [_fixed_text(p) or "_" for p in parts]
    line = " ".join(words)
    if why := _text_writes(line):
        return why
    spoken = line.split()
    if spoken and PurePosixPath(spoken[0]).stem.lower() in _SHELLS:
        # bash -c "acme issues delete 5"
        spoken = spoken[1:]
        while spoken and spoken[0].startswith(("-", "/")):
            spoken.pop(0)
        line = " ".join(spoken)
    for command in _NEXT_COMMAND.split(line) if len(parts) < 4 else [line]:
        words = command.split()
        words = _run_by(words)
        if words and words[0] in _ONLY_TEXT:
            continue
        if verb := _command_verb(words, comments):
            return f"runs a command that can {verb}"
    return ""


def _run_by(words: Sequence[str]) -> Sequence[str]:
    """What `python tool.py delete 5` runs; *words* itself when no runner starts it."""
    if not words or not _RUNNER.fullmatch(PurePosixPath(words[0]).stem.lower()):
        return words
    for i, word in enumerate(words[1:], 1):
        if word in ("-c", "-e", "-"):
            return []
        if not word.startswith("-"):
            return words[i:]
    return []


def _fixed_places(words: Sequence[ast.AST]) -> int:
    """How many places of a command are filled, however its flags are read."""
    spoken = [_fixed_text(w) or "_" for w in words]
    return sum(
        not w.startswith("-") and (i == 0 or not spoken[i - 1].startswith("-"))
        for i, w in enumerate(spoken)
    )


def _has_self(function: ast.AST) -> bool:
    plain = [*function.args.posonlyargs, *function.args.args]
    return bool(plain) and plain[0].arg in ("self", "cls")


def _arguments(function: ast.AST) -> tuple[dict[str, Optional[int]], set[str]]:
    """Each argument's place in a call, and those left empty unless the caller fills them."""
    args = function.args
    plain = [*args.posonlyargs, *args.args]
    first = 1 if _has_self(function) else 0
    places: dict[str, Optional[int]] = {a.arg: i for i, a in enumerate(plain[first:])}
    places |= {a.arg: None for a in args.kwonlyargs}
    optional = {
        a.arg
        for a, default in [
            *zip(reversed(plain), reversed(args.defaults)),
            *zip(args.kwonlyargs, args.kw_defaults),
        ]
        if default is not None and _is_empty(default)
    }
    return places, optional


def _default_of(function: ast.AST, name: str) -> Optional[ast.AST]:
    """What *function* uses for the argument *name* when its caller gives none."""
    args = function.args
    plain = [*args.posonlyargs, *args.args]
    pairs = [
        *zip(reversed(plain), reversed(args.defaults)),
        *zip(args.kwonlyargs, args.kw_defaults),
    ]
    return next((default for a, default in pairs if a.arg == name), None)


def _passed_on(function: ast.AST) -> Optional[_PassedOn]:
    """What *function* sends only when its caller gives it, if that is all it sends."""
    places, optional = _arguments(function)
    args = function.args
    extra = args.kwarg.arg if args.kwarg else ""
    every = set(places) | {a.arg for a in (args.vararg, args.kwarg) if a}
    assigned: dict[str, list[ast.AST]] = {}
    inner = list(ast.walk(function))
    for node in inner:
        targets = getattr(node, "targets", None) or [getattr(node, "target", None)]
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
            for target in targets:
                if isinstance(target, ast.Name) and node.value is not None:
                    assigned.setdefault(target.id, []).append(node.value)

    def named_in(values: list[ast.AST]) -> Optional[set[str]]:
        """The names *values* use; None when they send something anyway."""
        names: set[str] = set()
        for value in values:
            if isinstance(value, ast.Constant) and not _is_empty(value):
                return None
            for part in ast.walk(value):
                if isinstance(part, ast.Dict) and part.keys:
                    return None  # {"done": True, "note": note}
                if isinstance(part, ast.Name):
                    names.add(part.id)
        return names

    used: dict[str, Optional[set[str]]] = {}  # each name's values, read once

    def sources(values: list[ast.AST]) -> Optional[set[str]]:
        """The arguments *values* come from; None when they send something anyway."""
        waiting = named_in(values)
        seen: set[str] = set()
        while waiting:
            name = waiting.pop()
            seen.add(name)
            if name not in used:
                used[name] = named_in(assigned.get(name, []))
            if used[name] is None:
                return None
            waiting |= used[name] - seen
        return None if waiting is None else seen & every

    out = _PassedOn({})
    for node in inner:
        if isinstance(node, ast.IfExp):
            # method = "POST" if data else "GET"
            asked = sources([node.test])
            if asked and asked <= optional:
                methods = {
                    id(v)
                    for v in (node.body, node.orelse)
                    if isinstance(v, ast.Constant) and v.value in _WRITE_METHODS
                }
                if methods:
                    out.calls |= methods
                    out.arguments |= {name: places[name] for name in asked}
        if not isinstance(node, ast.Call) or _called(node) not in (
            "urlopen",
            "Request",
        ):
            continue
        if extra and any(
            k.arg is None and _name_of(k.value) == extra for k in node.keywords
        ):
            out.calls.add(id(node))
            out.arguments |= {"data": None, "method": None}
            continue
        if not _bodies(node):
            continue
        given = sources(_bodies(node))
        if given and given <= optional:
            out.calls.add(id(node))
            out.arguments |= {name: places[name] for name in given}
    return out if out.calls else None


def _others(tree: ast.Module, subcommand: Sequence[str]) -> Optional[set[int]]:
    """Where *tree* names the functions of every sub-command but this one.

    None when it doesn't show which function *subcommand* runs.
    """
    functions = {
        n.name
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    #: Each word, the function it names, the table or helper that pairs them, and
    #: where the word is written.
    named: list[tuple[str, ast.Name, tuple, Optional[ast.AST]]] = []
    #: The word each parser's name was made with, where it is written.
    parsers: dict[str, Optional[ast.AST]] = {}
    #: The top-level function or class each node is in; "" for what is in none.
    home: dict[int, str] = {}
    for part in tree.body:
        apart = isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        home |= {id(n): part.name if apart else "" for n in ast.walk(part)}
    #: Where each table or helper pairs words with functions, and its names.
    kept_in: dict[tuple, set[str]] = {}

    def is_ours(node: Optional[ast.AST]) -> bool:
        return isinstance(node, ast.Name) and node.id in functions

    def word_of(made: ast.AST) -> Optional[ast.AST]:
        is_parser = isinstance(made, ast.Call) and _called(made) == "add_parser"
        first = made.args[0] if is_parser and made.args else None
        return first if _is_word(first) else None

    ordered = [n for n in ast.walk(tree) if hasattr(n, "lineno")]
    # A line's assignment is read before the calls in it.
    for node in sorted(ordered, key=lambda n: (n.lineno, n.col_offset)):
        if isinstance(node, ast.Call):
            called = _called(node)
            if called in _FINDS_BY_NAME or (
                called == "getattr"
                and len(node.args) > 1
                and not _is_word(node.args[1])
            ):
                return None  # any function may be the one it runs
            values = [*node.args, *(k.value for k in node.keywords)]
            ours = [v for v in values if is_ours(v)]
            written = next((a for a in node.args if _is_word(a)), None)
            # Commands may be registered in several functions of one script.
            pairs: tuple = ("call", home.get(id(node), ""), called)
            if called == "set_defaults" and isinstance(node.func, ast.Attribute):
                on, pairs = node.func.value, ("parsers",)
                written = word_of(on) or parsers.get(_name_of(on))
            if written is not None and written.value and ours:
                named += [
                    (written.value, function, pairs, written) for function in ours
                ]
                kept_in.setdefault(pairs, set()).add(home.get(id(node), ""))
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = getattr(node, "targets", None) or [node.target]
            names = {t.id for t in targets if isinstance(t, ast.Name)}
            if isinstance(node.value, ast.Call):
                parsers |= dict.fromkeys(names, word_of(node.value))
            for part in ast.walk(node.value) if node.value else ():
                if isinstance(part, ast.Dict):
                    kept_in.setdefault(("table", id(part)), set()).update(names)
        elif isinstance(node, ast.Dict):
            pairs = ("table", id(node))
            kept_in.setdefault(pairs, set()).add(home.get(id(node), ""))
            named += [
                (k.value, v, pairs, k)
                for k, v in zip(node.keys, node.values)
                if _is_word(k) and is_ours(v)
            ]
    line = " ".join(subcommand)
    chosen = [entry for entry in named if entry[0] in (*subcommand, line)]
    # `issues wipe`: with groups in groups, one word doesn't settle what runs.
    longer = any(word.startswith(line + " ") for word, _, _, _ in named)
    if not chosen or longer or _groups_in_groups(tree):
        return None
    wanted = {function.id for _, function, _, _ in chosen}
    # `with_retry("stale", drop_old)` elsewhere is a call, not another sub-command.
    listed_in = {pairs for _, _, pairs, _ in chosen}
    # `def cmd_report(a): COMMANDS["add"](a)` may run any other in its table.
    reached = _reached_names(tree, wanted)
    listed_in -= {pairs for pairs in listed_in if kept_in[pairs] & reached}
    return {
        id(part)
        for _, function, pairs, written in named
        if function.id not in wanted and pairs in listed_in
        for part in (function, written)
        if part is not None
    }


def _groups_in_groups(tree: ast.Module) -> bool:
    """Whether a sub-command may have sub-commands of its own."""
    made = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and _called(n) == "add_subparsers"
    ]
    if len(made) != 1:
        return bool(made)
    # The only one in the text may still make several: in a loop, or in a helper that
    # is handed the parser and used more than once.
    on = _name_of(getattr(made[0].func, "value", None))
    used: dict[str, int] = {}
    for node in ast.walk(tree):
        if _is_loaded(node):
            used[_name_of(node)] = used.get(_name_of(node), 0) + 1
    for node in ast.walk(tree):
        several = isinstance(node, (ast.For, ast.AsyncFor, ast.While))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            several = used.get(node.name, 0) > 1 and on in _arguments(node)[0]
        if several and any(n is made[0] for n in ast.walk(node)):
            return True
    return False


def _reached_names(tree: ast.Module, begin: Iterable[str]) -> set[str]:
    """The names used by the top-level functions *begin* and all they lead to."""
    parts: dict[str, list[ast.AST]] = {}
    for part in tree.body:
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            parts.setdefault(part.name, []).append(part)
    out: set[str] = set()
    waiting = set(begin)
    while waiting:
        name = waiting.pop()
        out.add(name)
        for part in parts.pop(name, ()):
            used = {n.id for n in ast.walk(part) if isinstance(n, ast.Name)}
            out |= used
            waiting |= used & set(parts)
    return out


def _entered(tree: ast.Module) -> set[str]:
    """Functions a library may call without the script naming them."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            made_by = {
                (
                    _called(d)
                    if isinstance(d, ast.Call)
                    else _name_of(d) or getattr(d, "attr", "")
                )
                for d in node.decorator_list
            }
            if made_by - _PLAIN_DECORATORS:
                out.add(node.name)
        elif isinstance(node, ast.ClassDef) and node.bases:
            out |= {n.name for n in node.body if hasattr(n, "decorator_list")}
    return out


def _split_module(tree: ast.Module) -> tuple[list[ast.AST], list[ast.AST]]:
    """What importing a module runs, and the functions it only defines."""
    always: list[ast.AST] = []
    functions: list[ast.AST] = []
    waiting: list[ast.AST] = [tree]
    while waiting:
        node = waiting.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.append(child)
                # Its decorators and defaults run as it is defined.
                defaults = [*child.args.defaults, *child.args.kw_defaults]
                for part in [*child.decorator_list, *defaults]:
                    always += ast.walk(part) if part else ()
            else:
                always.append(child)
                waiting.append(child)
    return always, functions


def _strings(tree: ast.AST, only: Optional[set[int]] = None) -> str:
    """The text a program uses, without its docstrings; of the nodes in *only*."""
    unused = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    return "\n".join(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in unused
        and (only is None or id(node) in only)
    )


def _imported(tree: ast.AST) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out |= set(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            out |= set((node.module or "").split(".")) | {a.name for a in node.names}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # importlib.import_module("scripts._client")
            if re.fullmatch(r"\w+(?:\.\w+)*", node.value):
                out.add(node.value.split(".")[-1])
    return out - {""}


def _names_in(nodes: Iterable[ast.AST]) -> set[str]:
    """Every name that could lead to a function, renamed imports included."""
    out: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.alias):
            out.add(node.name.split(".")[-1])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.add(node.value)  # getattr(client, "remove")
        elif name := _name_of(node):
            out.add(name)
    return out
