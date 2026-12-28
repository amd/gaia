# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Dev servers: ``<project>/.gaia/launch.json``, parsed here and only here.

A folder with no launch.json but with HTML files gets a static server
(:func:`static_spec`): Python's ``http.server`` bound to 127.0.0.1. This
module also knows what a server command looks like (:func:`server_in_command`,
:func:`server_in_python`), so the tools that wait for a command to finish
refuse one and point at ``dev_server`` instead.

The agent writes the file with ``write_file`` and the user can edit it. It has
the shape of Claude Code's ``.claude/launch.json``::

    {"version": "0.0.1",
     "configurations": [
       {"name": "web", "runtimeExecutable": "npm", "runtimeArgs": ["run", "dev"],
        "port": 5173, "cwd": "apps/web", "env": {"NODE_ENV": "development"},
        "url": "/"}]}

GAIA desktop's main process runs the servers (``dev-servers.cjs``). This
module turns a name into a :class:`DevServerSpec` main can run, never a shell
string, and gives it the digest its approval is keyed on, so writing or
editing the file approves nothing.

Every server listens on loopback only. For the commands :data:`LOOPBACK_BINDS`
knows, a configuration with no bind flag gets one, and one bound elsewhere is
refused; main checks the bound address of every server once its port answers.
"""

from __future__ import annotations

import ast
import errno
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from gaia import frozen
from gaia.agents.base.call_risk import DESTRUCTIVE, shell_command_risk
from gaia.agents.base.tool_grants import launch_digest

LAUNCH_FILE = Path(".gaia") / "launch.json"
STATIC_NAME = "static"
#: A folder's static server prefers one port in this range, so "Always" sticks.
STATIC_PORTS = range(18000, 19000)

#: Environment names a configuration may set. ``dev-servers.cjs`` applies the
#: same rule; both test it against ``bridge/dev_server_env.json``.
ENV_NAMES = frozenset(
    {
        "BROWSER",
        "CI",
        "DEBUG",
        "FORCE_COLOR",
        "HOST",
        "HOSTNAME",
        "LOG_LEVEL",
        "NODE_ENV",
        "NO_COLOR",
        "PORT",
        "PYTHONUNBUFFERED",
        "TZ",
    }
)
ENV_PREFIXES = ("VITE_", "NEXT_PUBLIC_", "REACT_APP_", "PUBLIC_")

DEFAULT_READY_TIMEOUT_S = 60
MAX_READY_TIMEOUT_S = 120

_EXAMPLE = (
    '{"version": "0.0.1", "configurations": [{"name": "web", '
    '"runtimeExecutable": "npm", "runtimeArgs": ["run", "dev"], "port": 5173}]}'
)
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class LaunchConfigError(ValueError):
    """What is wrong with launch.json, written for the model: the file, the field, the fix."""


@dataclass(frozen=True)
class DevServerSpec:
    """One configuration, resolved: what main runs, and where."""

    name: str
    argv: Tuple[str, ...]
    cwd: Path
    port: int
    env: Tuple[Tuple[str, str], ...]
    url_path: str
    ready_timeout_s: int

    @property
    def command_line(self) -> str:
        """What the approval prompt shows. Never run through a shell."""
        return shlex.join(self.argv)

    @property
    def url(self) -> str:
        return f"http://localhost:{self.port}{self.url_path}"

    @property
    def key(self) -> str:
        """Main's handle: two projects may both have a server named "web"."""
        return server_key(self.cwd, self.name)

    @property
    def digest(self) -> str:
        """What an approval covers. An edit to argv, cwd, port or env changes it."""
        return launch_digest(
            self.command_line, str(self.cwd), self.port, dict(self.env)
        )

    def prompt_args(self) -> Dict[str, Any]:
        """The approval prompt's arguments; ``tool_grants`` keys "Always" on them."""
        args: Dict[str, Any] = {
            "action": "start",
            "name": self.name,
            "command": self.command_line,
            "folder": str(self.cwd),
            "port": self.port,
        }
        if self.env:
            args["env"] = dict(self.env)
        return args

    def to_wire(self) -> Dict[str, Any]:
        """``DevServerSpec`` in contract.d.ts."""
        return {
            "name": self.name,
            "argv": list(self.argv),
            "cwd": str(self.cwd),
            "port": self.port,
            "env": dict(self.env),
            "url": self.url,
            "readyTimeoutMs": self.ready_timeout_s * 1000,
        }


def server_key(cwd: Path, name: str) -> str:
    return hashlib.sha256(f"{cwd}\0{name}".encode("utf-8")).hexdigest()[:16]


def env_name_allowed(name: str) -> bool:
    return name in ENV_NAMES or (
        name.startswith(ENV_PREFIXES) and re.fullmatch(r"[A-Z0-9_]+", name) is not None
    )


def launch_file(project: Path) -> Path:
    return project / LAUNCH_FILE


def load_specs(
    project: Path, *, allowed: Callable[[Path], bool]
) -> List[DevServerSpec]:
    """Every configuration in ``project``'s launch.json, or one error naming the fix.

    ``allowed`` says whether a folder is inside the chat's allowed folders;
    the project and every ``cwd`` must be. Never a partial list.
    """
    project = project.expanduser().resolve()
    if not allowed(project):
        raise LaunchConfigError(
            f"{project} is outside the folders this chat may use. Ask the user to "
            "give GAIA access to it, then try again."
        )
    path = launch_file(project)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise LaunchConfigError(
            f"{path} does not exist. Write it with write_file, then call "
            f"browser-pane/dev_server again. Example: {_EXAMPLE}"
        ) from None
    except OSError as e:
        raise LaunchConfigError(f"Could not read {path}: {e}") from e
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise LaunchConfigError(
            f"{path} is not valid JSON ({e}). Example: {_EXAMPLE}"
        ) from e
    configs = data.get("configurations") if isinstance(data, dict) else None
    if not isinstance(configs, list) or not configs:
        raise LaunchConfigError(
            f'{path} needs a "configurations" list with at least one server. Example: {_EXAMPLE}'
        )
    specs = [_parse(path, project, n, c, allowed) for n, c in enumerate(configs, 1)]
    names = [s.name for s in specs]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise LaunchConfigError(
            f"{path} names more than one server {', '.join(dupes)}; names must differ."
        )
    return specs


def spec_named(
    project: Path, name: str, *, allowed: Callable[[Path], bool]
) -> DevServerSpec:
    """The configuration called ``name``, or the only one when ``name`` is empty."""
    specs = load_specs(project, allowed=allowed)
    if not name and len(specs) == 1:
        return specs[0]
    for spec in specs:
        if spec.name == name:
            return spec
    listed = ", ".join(s.name for s in specs)
    what = f'no server named "{name}"' if name else "more than one server"
    raise LaunchConfigError(
        f"{launch_file(project)} has {what}. Its servers: {listed}. Pass name=."
    )


def resolve_spec(
    project: Path,
    name: str,
    *,
    allowed: Callable[[Path], bool],
    static_port: Callable[[str], int],
) -> DevServerSpec:
    """launch.json's server called ``name``; for a plain HTML folder, its static server.

    ``static_port`` maps the static server's key to its port, so the prompt
    and the run agree on one port without picking it twice.
    """
    project = project.expanduser().resolve()
    if launch_file(project).is_file():
        return spec_named(project, name, allowed=allowed)
    if not allowed(project):
        raise LaunchConfigError(
            f"{project} is outside the folders this chat may use. Ask the user to "
            "give GAIA access to it, then try again."
        )
    if not project.is_dir():
        raise LaunchConfigError(f"{project} is not a folder.")
    if not any(project.glob("*.htm*")):
        raise LaunchConfigError(
            f"{project} has no .html file and no {LAUNCH_FILE}. For a plain web "
            "page, write index.html there and call browser-pane/dev_server again; it "
            "is served "
            f"with no setup. For an app with its own dev command, write "
            f"{launch_file(project)} with write_file. Example: {_EXAMPLE}"
        )
    if name and name != STATIC_NAME:
        raise LaunchConfigError(
            f'{project} has no {LAUNCH_FILE}, so its only server is "{STATIC_NAME}", '
            f"which serves its files. Leave name empty, or write {LAUNCH_FILE} to "
            f'define "{name}".'
        )
    return static_spec(project, static_port(server_key(project, STATIC_NAME)))


def static_spec(folder: Path, port: int) -> DevServerSpec:
    """Serve ``folder``'s files on 127.0.0.1 only; nothing else on the network sees it."""
    folder = folder.expanduser().resolve()
    # Runs from ``folder``, and neither form imports anything from there. The
    # frozen gaia is no Python: it runs only its own bundled modules, by name.
    script = str(Path(__file__).resolve().with_name("static_server.py"))
    start = (
        (sys.executable, "-m", "gaia.browser.static_server")
        if frozen.core_executable
        else (sys.executable, "-I", script)
    )
    return DevServerSpec(
        name=STATIC_NAME,
        argv=(
            *start,
            "--port",
            str(port),
            "--directory",
            str(folder),
        ),
        cwd=folder,
        port=port,
        env=(),
        url_path="/",
        ready_timeout_s=DEFAULT_READY_TIMEOUT_S,
    )


#: The port each folder's static server was given in this process, so a restart keeps it.
_STATIC_PICKS: Dict[str, int] = {}


def static_port(key: str, running: List[Dict[str, Any]]) -> int:
    """The port a static server keeps: its running one, else the one picked earlier, else a random free one.

    Random rather than derived from the folder, so another program can't
    know it in advance and be listening there first.
    """
    for server in running:
        if server.get("key") == key and server.get("status") in ("starting", "ready"):
            return int(server["port"])
    earlier = _STATIC_PICKS.get(key)
    if earlier and _free_loopback_port(earlier):
        return earlier
    for _ in range(20):
        port = STATIC_PORTS.start + secrets.randbelow(len(STATIC_PORTS))
        if _free_loopback_port(port):
            break
    else:
        port = _free_loopback_port(0)
    _STATIC_PICKS[key] = port
    return port


def _free_loopback_port(port: int) -> Optional[int]:
    """``port`` if nothing holds it on 127.0.0.1 or ::1, None if taken; 0 asks the OS for one.

    The static server listens on both, so both halves must be free.
    """
    for _ in range(20 if port == 0 else 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                if port == 0:
                    raise
                return None
            got = s.getsockname()[1]
            if _ipv6_loopback_free(got):
                return got
        if port != 0:
            return None
    raise OSError("no port free on both 127.0.0.1 and ::1 after 20 tries")


def _ipv6_loopback_free(port: int) -> bool:
    """True when ::1 has no listener on ``port``, or the machine has no IPv6."""
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    except OSError:
        return True
    with s:
        try:
            s.bind(("::1", port))
        except OSError as e:
            return e.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, 10049, 10047)
        return True


def _parse(
    path: Path, project: Path, n: int, config: Any, allowed: Callable[[Path], bool]
) -> DevServerSpec:
    where = f"{path}, configuration {n}"

    def bad(message: str) -> LaunchConfigError:
        return LaunchConfigError(f"{where}: {message} Example: {_EXAMPLE}")

    if not isinstance(config, dict):
        raise bad("each configuration must be an object.")
    name = config.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise bad('"name" must be a short name like "web" (letters, digits, - _ .).')
    exe = config.get("runtimeExecutable")
    if not isinstance(exe, str) or not exe.strip():
        raise bad(
            '"runtimeExecutable" must be the program to run, like "npm" or "node".'
        )
    rest = config.get("runtimeArgs", [])
    if not isinstance(rest, list) or not all(isinstance(a, str) for a in rest):
        raise bad('"runtimeArgs" must be a list of strings, like ["run", "dev"].')
    argv = (exe, *rest)
    if any("\x00" in a for a in argv):
        raise bad("the command holds a NUL character.")
    if shell_command_risk(shlex.join(argv)) == DESTRUCTIVE:
        raise bad(f"{shlex.join(argv)} deletes files; a dev server command must not.")
    port = config.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise bad('"port" must be the port the server listens on, from 1024 to 65535.')
    rel = config.get("cwd", ".")
    if not isinstance(rel, str):
        raise bad('"cwd" must be a folder inside the project, like "apps/web".')
    cwd = (project / rel).resolve()
    if cwd != project and project not in cwd.parents:
        raise bad(f'"cwd" {rel!r} leaves the project folder {project}.')
    if not cwd.is_dir():
        raise bad(f'"cwd" {rel!r} is not a folder ({cwd}).')
    if not allowed(cwd):
        raise bad(f"{cwd} is outside the folders this chat may use.")
    env = config.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        raise bad(
            '"env" must map names to string values, like {"NODE_ENV": "development"}.'
        )
    refused = sorted(k for k in env if not env_name_allowed(k))
    if refused:
        raise bad(
            f"env {', '.join(refused)} is not allowed. Allowed: {', '.join(sorted(ENV_NAMES))}, "
            f"and names starting {', '.join(ENV_PREFIXES)}."
        )
    exposed = [
        k for k in ("HOST", "HOSTNAME") if k in env and not loopback_host(env[k])
    ]
    if exposed:
        raise bad(
            f"env {', '.join(f'{k}={env[k]}' for k in exposed)} would let other "
            "computers on the network reach the server. Use 127.0.0.1, or leave it out."
        )
    try:
        argv = bind_loopback(argv, port)
    except ValueError as e:
        raise bad(str(e)) from e
    url = config.get("url", "/")
    if not isinstance(url, str) or not url.startswith("/"):
        raise bad('"url" must be a path on the server, like "/" or "/settings".')
    timeout = config.get("readyTimeoutSeconds", DEFAULT_READY_TIMEOUT_S)
    if (
        not isinstance(timeout, int)
        or isinstance(timeout, bool)
        or not 1 <= timeout <= MAX_READY_TIMEOUT_S
    ):
        raise bad(f'"readyTimeoutSeconds" must be from 1 to {MAX_READY_TIMEOUT_S}.')
    return DevServerSpec(
        name=name,
        argv=argv,
        cwd=cwd,
        port=port,
        env=tuple(sorted(env.items())),
        url_path=url,
        ready_timeout_s=timeout,
    )


# ------------------------------------------------------------- loopback binds


@dataclass(frozen=True)
class LoopbackBind:
    """How one dev server picks its listen address: its flags, and the args that make it 127.0.0.1."""

    what: str
    pattern: "re.Pattern[str]"
    flags: Tuple[str, ...]
    loopback: Callable[[int], Tuple[str, ...]]


#: Matched like :data:`SHELL_SERVERS`, on the command after :func:`_normalize`.
LOOPBACK_BINDS: Tuple[LoopbackBind, ...] = (
    LoopbackBind(
        "Python's http.server",
        re.compile(r"^http\.server\b"),
        ("--bind", "-b"),
        lambda port: ("--bind", "127.0.0.1"),
    ),
    LoopbackBind(
        "Vite",
        re.compile(r"^vite( (dev|serve|preview)\b| -|$)"),
        ("--host",),
        lambda port: ("--host", "127.0.0.1"),
    ),
    LoopbackBind(
        "Next.js",
        re.compile(r"^next (dev|start)\b"),
        ("--hostname", "-H"),
        lambda port: ("--hostname", "127.0.0.1"),
    ),
    LoopbackBind(
        "serve",
        re.compile(r"^serve\b"),
        ("--listen", "-l", "-p"),
        lambda port: ("--listen", f"tcp://127.0.0.1:{port}"),
    ),
    LoopbackBind(
        "http-server",
        re.compile(r"^http-server\b"),
        ("-a",),
        lambda port: ("-a", "127.0.0.1"),
    ),
    LoopbackBind(
        "webpack's dev server",
        re.compile(r"^(webpack (serve|s)|webpack-dev-server)\b"),
        ("--host",),
        lambda port: ("--host", "127.0.0.1"),
    ),
)


def loopback_host(value: str) -> bool:
    """True for localhost, 127.0.0.0/8 and ::1, bare or in a URL like tcp://127.0.0.1:3000."""
    host = urlsplit(value).hostname if "://" in value else value.strip("[]")
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _bind_value(argv: Tuple[str, ...], flags: Tuple[str, ...]) -> Tuple[bool, str]:
    """Whether a bind flag is present, and its value (empty when it has none)."""
    for n, arg in enumerate(argv):
        for flag in flags:
            if arg.startswith(f"{flag}="):
                return True, arg.split("=", 1)[1]
            if arg == flag:
                after = argv[n + 1] if n + 1 < len(argv) else ""
                return True, "" if after.startswith("-") else after
    return False, ""


def bind_loopback(argv: Tuple[str, ...], port: int) -> Tuple[str, ...]:
    """``argv`` bound to 127.0.0.1 when it is a server :data:`LOOPBACK_BINDS` knows.

    Adds the bind when there is none; raises ValueError naming the fix when
    the command binds anything else. Other commands come back unchanged, and
    main's check of the bound address covers them.
    """
    server = tuple(_normalize(list(argv)))
    for bind in LOOPBACK_BINDS:
        if not bind.pattern.search(" ".join(server)):
            continue
        present, value = _bind_value(server, bind.flags)
        if not present:
            return (*argv, *bind.loopback(port))
        if loopback_host(value):
            return argv
        given = repr(value) if value else "no address"
        raise ValueError(
            f"{bind.what} is given {given} to listen on, so other computers on the "
            f"network could reach it. Use {shlex.join(bind.loopback(port))} "
            "instead, or leave the flag out."
        )
    return argv


# ----------------------------------------------------- servers run the wrong way

PACKAGE_SCRIPT = "a package dev script"

#: What may follow the first word of a server's script name (``dev:web``). One
#: with any other part (``dev:seed``) may finish, and nothing could lift its
#: refusal, so it runs. gaiacpp has the same list in ``dev_servers.cpp``.
SERVER_SCRIPT_PARTS = (
    "admin",
    "all",
    "api",
    "app",
    "apps",
    "back",
    "backend",
    "client",
    "debug",
    "desktop",
    "dev",
    "development",
    "docs",
    "electron",
    "front",
    "frontend",
    "host",
    "hot",
    "http",
    "https",
    "live",
    "local",
    "mobile",
    "mock",
    "next",
    "open",
    "preview",
    "prod",
    "production",
    "proxy",
    "serve",
    "server",
    "site",
    "ssr",
    "staging",
    "start",
    "static",
    "storybook",
    "ui",
    "vite",
    "watch",
    "web",
    "website",
    "www",
)

#: Flask's own options, then the ``run`` command: ``--app run db upgrade`` is not one.
_FLASK_RUN = (
    r"^flask ((-A|--app|-e|--env-file) \S+ "
    r"|(?!(-A|--app|-e|--env-file) )-\S+ )*run( |$)"
)

#: What a never-ending server looks like, as one command after
#: :func:`_normalize` (``python -m X`` is ``X``, ``npx X`` is ``X``, a package
#: script is ``script NAME``). ``(what, pattern)``; ``what`` goes in the refusal.
SHELL_SERVERS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = tuple(
    (what, re.compile(pattern))
    for what, pattern in (
        ("Python's http.server", r"^(http\.server|SimpleHTTPServer)\b"),
        (
            PACKAGE_SCRIPT,
            r"(?i)^script (dev|start|serve|preview)([:._-]+("
            + "|".join(SERVER_SCRIPT_PARTS)
            + r"))*( |$)",
        ),
        ("Vite", r"^vite( (dev|serve|preview)\b| -|$)"),
        ("Next.js", r"^next (dev|start)\b"),
        (
            "a static file server",
            r"^(serve|http-server|live-server|browser-sync|webpack-dev-server)\b",
        ),
        ("webpack's dev server", r"^webpack (serve|s)\b"),
        ("Parcel", r"^parcel (?!build\b)"),
        ("Flask", _FLASK_RUN),
        (
            "an ASGI/WSGI server",
            r"^(uvicorn|gunicorn|hypercorn|daphne|waitress-serve)\b",
        ),
        ("Django's runserver", r"^manage\.py runserver\b"),
        ("PHP's built-in server", r"^php (\S+ )*-S\b"),
        ("a site server", r"^(jekyll|hugo|rails) (serve|server|s)\b"),
    )
)

#: The same, in Python source run by run_python or execute_python_file: the
#: calls that start one, by dotted name. Matched on the parsed code, so a
#: server written into a string (a file about to be saved) is not one.
PYTHON_SERVERS: Tuple[Tuple[str, Callable[[str], bool]], ...] = (
    ("serve_forever()", lambda name: name.endswith(".serve_forever")),
    (
        "an http.server / socketserver server",
        lambda name: name.rsplit(".", 1)[-1]
        in {"HTTPServer", "ThreadingHTTPServer", "TCPServer", "ThreadingTCPServer"},
    ),
    ("Python's http.server", lambda name: name.endswith("http.server.test")),
    ("app.run()", lambda name: name == "app.run"),
    ("uvicorn.run()", lambda name: name == "uvicorn.run"),
    (
        "aiohttp's run_app()",
        lambda name: name in ("web.run_app", "aiohttp.web.run_app"),
    ),
    ("waitress.serve()", lambda name: name == "waitress.serve"),
)

#: Calls that run a command line: one holding ``http.server`` starts Python's server.
_COMMAND_CALLS = frozenset(
    {
        "subprocess.run",
        "subprocess.Popen",
        "subprocess.call",
        "subprocess.check_call",
        "subprocess.check_output",
        "os.system",
        "os.popen",
    }
)

_SEPARATORS = frozenset({"&&", "||", ";", "|", "&", "(", ")", ";;"})
_WRAPPERS = frozenset({"nohup", "exec", "env", "time", "sudo", "command", "caffeinate"})
_RUNNERS = {"npx", "pnpx", "bunx"}
_SCRIPT_RUNNERS = {"npm", "pnpm", "yarn", "bun"}
_SHELLS = {"sh", "bash", "zsh"}
_PYTHON = re.compile(r"python[\d.]*|py")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def _is_assignment(token: str) -> bool:
    return _ASSIGNMENT.match(token) is not None


@dataclass(frozen=True)
class ServerMatch:
    """A server the call would start: what it is, and the folder it serves if the line says."""

    what: str
    folder: Optional[str] = None


def server_in_command(command: str) -> Optional[ServerMatch]:
    """The never-ending server ``command`` starts, or None. ``grep vite package.json`` is None."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = command.split()
    folder: Optional[str] = None
    segment: List[str] = []
    for token in [*tokens, ";"]:
        if token not in _SEPARATORS:
            segment.append(token)
            continue
        if segment[:1] == ["cd"] and len(segment) > 1:
            folder = _join(folder, segment[1])
        found = _segment_server(segment)
        if found is not None:
            return ServerMatch(found.what, _join(folder, found.folder))
        segment = []
    return None


def _join(folder: Optional[str], then: Optional[str]) -> Optional[str]:
    if folder is None or then is None:
        return then or folder
    return str(Path(folder) / then)


def _segment_server(argv: List[str]) -> Optional[ServerMatch]:
    while argv and (_is_assignment(argv[0]) or argv[0] in _WRAPPERS):
        argv = argv[1:]
    if len(argv) >= 3 and argv[1] == "-c":
        head = Path(argv[0]).name
        if head in _SHELLS:
            return server_in_command(argv[2])
        if _PYTHON.fullmatch(head):
            return server_in_python(argv[2])
    line = " ".join(_normalize(argv))
    for what, pattern in SHELL_SERVERS:
        if pattern.search(line):
            return ServerMatch(what, _flag_value(argv, ("--directory", "-d")))
    return None


def _normalize(argv: List[str]) -> List[str]:
    """``python -m X`` -> ``X``, ``python app.py`` -> ``app.py``, ``npx X`` -> ``X``, ``npm run X`` -> ``script X``."""
    if not argv:
        return argv
    head, rest = Path(argv[0]).name, argv[1:]
    if _PYTHON.fullmatch(head):
        while rest and rest[0].startswith("-") and rest[0] != "-m":
            rest = rest[1:]
        if rest[:1] == ["-m"]:
            return rest[1:]
        return [Path(rest[0]).name, *rest[1:]] if rest else []
    if head in _RUNNERS or argv[:2] in (
        ["pnpm", "dlx"],
        ["yarn", "dlx"],
        ["npm", "exec"],
    ):
        rest = rest[1:] if head not in _RUNNERS else rest
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        return _normalize(rest)
    if argv[:2] == ["bundle", "exec"]:
        return _normalize(argv[2:])
    if head in _SCRIPT_RUNNERS:
        if rest[:1] == ["run"]:
            rest = rest[1:]
        return ["script", *rest] if rest else [head]
    return [head, *rest]


def _flag_value(argv: List[str], flags: Tuple[str, ...]) -> Optional[str]:
    for n, arg in enumerate(argv[:-1]):
        if arg in flags:
            return argv[n + 1]
    return None


def server_in_python(source: str) -> Optional[ServerMatch]:
    """The never-ending server this Python source starts, or None.

    Source that does not parse never runs, so it starts nothing.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func)
        if name is None:
            continue
        for what, matches in PYTHON_SERVERS:
            if matches(name):
                return ServerMatch(what)
        if name in _COMMAND_CALLS and any(
            isinstance(arg, ast.Constant)
            and isinstance(arg.value, str)
            and re.search(r"\bhttp\.server\b", arg.value)
            for part in node.args
            for arg in ast.walk(part)
        ):
            return ServerMatch("Python's http.server")
    return None


def _dotted(func: ast.expr) -> Optional[str]:
    """``a.b.c`` for a call on a plain name or attribute chain, else None."""
    parts = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if not isinstance(func, ast.Name):
        return None
    parts.append(func.id)
    return ".".join(reversed(parts))


def dev_server_offered(agent: Any) -> bool:
    """Whether this chat can load the browser-pane skill's dev_server: GAIA desktop only."""
    return bool(getattr(agent, "_browser_pane_attached", False))


def server_refusal(what: str, folder: Optional[str], offered: bool) -> str:
    """The refusal for a server started the wrong way, naming the right way."""
    keeps = (
        "which usually keeps running"
        if what == PACKAGE_SCRIPT
        else "a server that never exits"
    )
    head = (
        f"Not run: this starts {what}, {keeps}. This tool waits "
        "for its command to finish, so it would hang the turn until it times out."
    )
    # Windows' timeout only waits. A standard Mac may have no timeout at all.
    if what == PACKAGE_SCRIPT and os.name != "nt" and sys.platform != "darwin":
        head += (
            " If this script ends by itself and GNU timeout is available,"
            " put `timeout 120` in front of the command."
        )
    return f"{head} {_how_to_serve(folder, offered)}"


def file_url_refusal(url: str, offered: bool) -> str:
    """browser_open's answer to a file:// URL: serve the file's folder instead."""
    from urllib.request import url2pathname

    path = Path(url2pathname(urlsplit(url).path))
    folder = path if path.is_dir() else path.parent
    return f"Error: the browser does not open file:// pages ({url}). " + _how_to_serve(
        str(folder), offered
    )


def _how_to_serve(folder: Optional[str], offered: bool) -> str:
    target = folder or "<the folder holding index.html>"
    if offered:
        return (
            "To show the page in the browser pane, call "
            f'browser-pane/dev_server(action="start", project="{target}"); call '
            'load_skill("browser-pane") first if it is not in your tools. A folder '
            "of HTML files needs no setup."
        )
    return (
        "Starting servers needs GAIA desktop's browser pane, which this chat does not "
        "have. Ask the user to run the server in their own terminal."
    )


def find_projects(roots: List[Path]) -> List[Path]:
    """The roots that hold a launch.json, for a call that names no project."""
    return [r for r in roots if launch_file(r).is_file()]


def describe(server: Dict[str, Any]) -> str:
    """One line per server, for the model: name, status, where it answers."""
    status = server.get("status")
    line = f"{server.get('name')}: {status}"
    if status in ("starting", "ready"):
        line += f" on port {server.get('port')} ({server.get('url')})"
    elif server.get("exitCode") is not None:
        line += f" (exit code {server['exitCode']})"
    return f"{line}, `{shlex.join(server.get('argv') or [])}` in {server.get('cwd')}"


def pick_running(servers: List[Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    """The server called ``name``, or the only one when ``name`` is empty."""
    if not name:
        return servers[0] if len(servers) == 1 else None
    found = [s for s in servers if s.get("name") == name]
    return found[0] if len(found) == 1 else None


__all__ = [
    "ENV_NAMES",
    "ENV_PREFIXES",
    "LAUNCH_FILE",
    "LOOPBACK_BINDS",
    "PYTHON_SERVERS",
    "SHELL_SERVERS",
    "STATIC_NAME",
    "DevServerSpec",
    "LaunchConfigError",
    "LoopbackBind",
    "ServerMatch",
    "bind_loopback",
    "describe",
    "dev_server_offered",
    "env_name_allowed",
    "file_url_refusal",
    "find_projects",
    "launch_file",
    "load_specs",
    "loopback_host",
    "pick_running",
    "resolve_spec",
    "server_in_command",
    "server_in_python",
    "server_refusal",
    "spec_named",
    "static_port",
    "static_spec",
]
