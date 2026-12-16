# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run Python the way ``python`` does, frozen or not.

A PyInstaller build carries no interpreter: ``sys.executable`` is the agent
binary, so ``[sys.executable, script]`` hands the script path to the agent's
own argument parser and nothing runs. A frozen agent re-launches itself with
:data:`RUN_PYTHON_FILE_FLAG` instead; its entry point
(``hub/agents/gaia/python/packaging/server.py``) passes argv to
:func:`dispatch` before it parses or imports anything else, and the script
runs on the binary's own bundled libraries.

A script that itself starts ``sys.executable`` -- ``-m <module>``, ``-c
<code>``, ``<file.py>`` -- reaches the same binary, so :func:`dispatch` also
takes those interpreter forms. ``-m pip`` gets a plain "can't install here"
instead of the agent's argparse error.

Stdlib only: the frozen child imports this module before the user's script,
so anything it imports lands in that script's ``sys.modules``.
"""

from __future__ import annotations

import builtins
import importlib.util
import io
import os
import re
import runpy
import stat
import sys
import traceback
from typing import Callable, Dict, List, Optional, Sequence, Tuple

#: Internal argv selector; never a user-facing flag.
RUN_PYTHON_FILE_FLAG = "--gaia-run-python-file"

#: Folders a script may not open files in, joined with ``os.pathsep``. The
#: tools set it to the credential folders the file tools refuse.
GUARDED_FOLDERS_ENV = "GAIA_GUARDED_FOLDERS"

#: Install name -> import name of what the frozen binary bundles for scripts.
#: The run_python / execute_python_file descriptions name the same set.
BUNDLED_LIBRARIES: Dict[str, str] = {
    "pypdf": "pypdf",
    "pypdfium2": "pypdfium2",
    "python-docx": "docx",
    "python-pptx": "pptx",
    "openpyxl": "openpyxl",
    "xlsxwriter": "xlsxwriter",
    "reportlab": "reportlab",
    "pandas": "pandas",
    "numpy": "numpy",
    "matplotlib": "matplotlib",
}

#: ``-m`` targets that install packages; a frozen build has nowhere to put them.
_INSTALLERS = frozenset({"pip", "pip3", "ensurepip", "venv", "virtualenv", "uv"})

# Interpreter options that take no value, and those that take one. Accepted
# and ignored, so ``[sys.executable, "-u", "x.py"]`` still runs.
_FLAGS = frozenset({"-u", "-B", "-E", "-s", "-S", "-I", "-O", "-OO", "-q", "-P"})
_FLAGS_WITH_VALUE = frozenset({"-X", "-W"})


def is_frozen() -> bool:
    """True inside a PyInstaller (or similar) frozen build."""
    return bool(getattr(sys, "frozen", False))


# From source the script still starts through run_python_file, so the guard
# below is in place before its first line runs. The package folder is on
# sys.path only for that import; the script's own path is set as CPython would.
_SOURCE_LAUNCHER = (
    "import sys; "
    f"sys.path[0] = {os.path.dirname(os.path.abspath(__file__))!r}; "
    "from gaia_python_runner import run_python_file; "
    "sys.path.pop(0); "
    "sys.exit(run_python_file(sys.argv[1:]))"
)


def python_command(script: os.PathLike | str, args: Sequence[str] = ()) -> List[str]:
    """The argv that runs *script* with *args* as ``python script args`` would.

    Frozen, the child must inherit PyInstaller's ``_PYI_*`` environment: with
    it a one-file binary reuses this process's unpacked bundle (about 2 s per
    run) instead of unpacking itself again (about 25 s).
    """
    if is_frozen():
        return [sys.executable, RUN_PYTHON_FILE_FLAG, str(script), *args]
    return [sys.executable, "-c", _SOURCE_LAUNCHER, str(script), *args]


def requests_run_python_file(argv: Sequence[str]) -> bool:
    """Whether *argv* (without the program name) selects :func:`run_python_file`."""
    return bool(argv) and argv[0] == RUN_PYTHON_FILE_FLAG


def interpreter_request(
    argv: Sequence[str],
) -> Optional[Tuple[str, str, List[str]]]:
    """``(kind, target, args)`` when *argv* is a ``python`` command line, else None.

    *kind* is ``"module"`` (``-m``), ``"code"`` (``-c``) or ``"file"``. The
    agent's own argv never has these shapes -- it takes no positional and no
    ``-m``/``-c`` -- so matching them cannot steal an agent launch.
    """
    i = 0
    while i < len(argv):
        if argv[i] in _FLAGS:
            i += 1
        elif argv[i] in _FLAGS_WITH_VALUE:
            i += 2
        else:
            break
    if i >= len(argv):
        return None
    head, rest = argv[i], list(argv[i + 1 :])
    for option, kind in (("-m", "module"), ("-c", "code")):
        if head == option and rest:
            return kind, rest[0], rest[1:]
        if head.startswith(option) and len(head) > 2:
            return kind, head[2:], rest
    if not head.startswith("-"):
        return "file", head, rest
    return None


def interpreter_options(argv: Sequence[str]) -> Tuple[bool, bool]:
    """``(isolated, utf8)``: whether *argv*'s leading options ask for ``-I`` and ``-X utf8``.

    gaiacpp starts its tool host as ``<python> -I -X utf8 -m gaia.toolhost``, and
    names this binary as that python in a frozen install.
    """
    isolated = utf8 = False
    i = 0
    while i < len(argv):
        if argv[i] in _FLAGS:
            isolated = isolated or argv[i] == "-I"
            i += 1
        elif argv[i] in _FLAGS_WITH_VALUE:
            if argv[i] == "-X" and i + 1 < len(argv) and argv[i + 1] in ("utf8", "utf8=1"):
                utf8 = True
            i += 2
        else:
            break
    return isolated, utf8


def _exit_code(code: object) -> int:
    """The process exit status ``SystemExit(code)`` produces under CPython."""
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    print(code, file=sys.stderr)
    return 1


def _user_traceback(exc: BaseException):
    """*exc*'s traceback without the leading runner and ``runpy`` frames."""
    tb = exc.__traceback__
    while tb is not None and tb.tb_frame.f_globals.get("__name__") in (
        __name__,
        "runpy",
    ):
        tb = tb.tb_next
    return tb


_ISOLATED = False  # -I: neither the script's folder nor PYTHONPATH goes on sys.path


def _prepend_import_paths(first: str) -> None:
    """``sys.path`` as CPython builds it: *first*, then ``PYTHONPATH``; nothing under ``-I``.

    A frozen interpreter ignores ``PYTHONPATH``, and the tools put the user's
    project there so a script can import it.
    """
    if _ISOLATED:
        return
    entries = [first]
    entries += [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    for entry in reversed(entries):
        while entry in sys.path:
            sys.path.remove(entry)
        sys.path.insert(0, entry)


def _drop_user_import_paths() -> None:
    """``-I`` for a process already started: the working folder and ``PYTHONPATH`` leave ``sys.path``."""
    user = {"", os.getcwd()}
    user.update(p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p)
    user_real = {os.path.normcase(os.path.realpath(p)) for p in user if p}
    sys.path[:] = [
        p
        for p in sys.path
        if p not in user and os.path.normcase(os.path.realpath(p or ".")) not in user_real
    ]


def _apply_utf8_mode(force: bool = False) -> None:
    """Text files default to UTF-8 when ``PYTHONUTF8=1`` asks for it.

    A frozen interpreter ignores ``PYTHONUTF8``, so a script's bare
    ``open(path, "w")`` wrote the locale codec (cp1252 on Windows). Covers
    ``open``/``io.open`` and what ``pathlib`` resolves through
    ``io.text_encoding``; ``locale.getpreferredencoding()``, ``subprocess``
    text mode and a bare ``io.TextIOWrapper`` stay on the locale codec.
    """
    if sys.flags.utf8_mode or (os.environ.get("PYTHONUTF8") != "1" and not force):
        return
    real_open = io.open
    real_text_encoding = io.text_encoding

    def open_utf8(file, mode="r", buffering=-1, encoding=None, *args, **kwargs):
        if encoding is None and "b" not in mode:
            encoding = "utf-8"
        return real_open(file, mode, buffering, encoding, *args, **kwargs)

    def text_encoding(encoding, stacklevel=2):
        if encoding is None:
            return "utf-8"
        return real_text_encoding(encoding, stacklevel + 1)

    builtins.open = io.open = open_utf8
    io.text_encoding = text_encoding


def _set_output_encoding(encoding: Optional[str]) -> None:
    if not encoding:
        return
    name, _, errors = encoding.partition(":")
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding=name or None, errors=errors or None)


def _run(body: Callable[[], object]) -> int:
    """Run *body* as CPython runs ``__main__``: exit status, traceback, flush."""
    try:
        body()
    except SystemExit as exc:
        return _exit_code(exc.code)
    except BaseException as exc:  # noqa: BLE001 - reported like CPython does
        traceback.print_exception(type(exc), exc, _user_traceback(exc))
        return 1
    finally:
        # A script may close stdout itself (json.tool does); CPython allows it.
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and not stream.closed:
                stream.flush()
    return 0


def _run_file(script: str, args: Sequence[str]) -> int:
    path = os.path.abspath(script)
    if not os.path.isfile(path):
        print(
            f"{sys.executable}: can't open file {path!r}: "
            "[Errno 2] No such file or directory",
            file=sys.stderr,
        )
        return 2
    sys.argv = [path, *args]
    _prepend_import_paths(os.path.dirname(os.path.realpath(path)))
    return _run(lambda: runpy.run_path(path, run_name="__main__"))


def no_install_message(module: str) -> str:
    """Why ``-m <installer>`` does nothing here, and what to use instead."""
    return (
        f"{module} is not available: packages can't be installed in this GAIA "
        f"build. Bundled for scripts: {', '.join(BUNDLED_LIBRARIES)}, and the "
        "Python standard library."
    )


def _run_module(module: str, args: Sequence[str]) -> int:
    if module.split(".")[0] in _INSTALLERS:
        print(no_install_message(module), file=sys.stderr)
        return 1
    _prepend_import_paths(os.getcwd())
    try:
        found = importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        found = False
    if not found:
        print(f"{sys.executable}: No module named {module}", file=sys.stderr)
        return 1
    sys.argv = [module, *args]
    return _run(lambda: runpy.run_module(module, run_name="__main__", alter_sys=True))


def _run_code(code: str, args: Sequence[str]) -> int:
    sys.argv = ["-c", *args]
    _prepend_import_paths("")
    namespace = {"__name__": "__main__", "__builtins__": builtins}
    # The interpreter's own `-c`: the code is what the caller asked to run.
    return _run(
        lambda: exec(compile(code, "<string>", "exec"), namespace)  # nosec B102
    )


def _within(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _file_ids(folders: Sequence[str]) -> set:
    """``(device, inode)`` of every file in *folders*."""
    ids = set()
    for folder in folders:
        for current, _dirs, files in os.walk(folder):
            for name in files:
                try:
                    st = os.stat(os.path.join(current, name))
                except OSError:
                    continue  # removed or locked mid-walk
                ids.add((st.st_dev, st.st_ino))
    return ids


def guarded_open_refusal(
    path: object, folders: Sequence[str], ids: Optional[set] = None
) -> Optional[str]:
    """Why opening *path* is refused: it is in, or a hard link into, *folders*.

    *ids* are the folders' :func:`_file_ids`, read once by the caller.
    """
    if isinstance(path, int) or path is None:
        return None
    try:
        real = os.path.realpath(os.fsdecode(path))
    except (TypeError, ValueError):
        return None
    for folder in folders:
        if _within(real, folder):
            return f"{real} is inside {folder}, which holds credentials"
    try:
        st = os.stat(real)
    except OSError:
        return None
    if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
        if (st.st_dev, st.st_ino) in (_file_ids(folders) if ids is None else ids):
            return f"{real} is the same file as one in a folder that holds credentials"
    return None


#: Audit events that copy, move, link, empty or delete files, with how many of their
#: leading args are paths. Windows copies through CopyFile2, which raises no
#: "open" event.
_MOVE_EVENTS: Dict[str, int] = {
    "os.rename": 2,
    "os.link": 2,
    "os.symlink": 2,
    "shutil.copyfile": 2,
    "shutil.copytree": 2,
    "_winapi.CopyFile2": 2,
    "os.remove": 1,
    "os.rmdir": 1,
    "shutil.rmtree": 1,
    "os.truncate": 1,
}


def guarded_move_refusal(path: object, folders: Sequence[str]) -> Optional[str]:
    """Why changing *path* is refused: it is in, or holds, one of *folders*."""
    if isinstance(path, int) or path is None:
        return None
    try:
        real = os.path.realpath(os.path.abspath(os.fsdecode(path)))
    except (TypeError, ValueError):
        return None
    for folder in folders:
        if _within(real, folder) or _within(folder, real):
            return f"{real} is in or holds {folder}, which holds credentials"
    return None


#: Audit events that start a program, and which of their args is the folder it runs in.
_SPAWN_EVENTS: Dict[str, Optional[int]] = {
    "subprocess.Popen": 2,
    "os.system": None,
    "os.exec": None,
    "os.posix_spawn": None,
    "os.spawn": None,
    "os.startfile": None,
    "os.startfile/2": None,
}

#: What separates the words of a command line handed over as one string.
_COMMAND_WORD_SPLIT = re.compile(r"[\s\"'=,;|&<>()]+")


def _spawn_words(args: Sequence[object]) -> List[str]:
    """Every word in a spawn event's *args*, command-line strings split up."""
    words: List[str] = []
    for arg in args:
        items = arg if isinstance(arg, (list, tuple)) else [arg]
        for item in items:
            if isinstance(item, (str, bytes, os.PathLike)):
                try:
                    text = os.fsdecode(item)
                except (TypeError, ValueError):
                    continue
                words.append(text)
                words.extend(w for w in _COMMAND_WORD_SPLIT.split(text) if w)
    return words


def guarded_spawn_refusal(
    event: str, args: Sequence[object], folders: Sequence[str], ids: set
) -> Optional[str]:
    """Why starting a program with *args* is refused: it names a guarded file.

    Catches a program handed a credential path (``cat ~/.ssh/id_rsa``) or run
    inside a guarded folder. A path the child builds for itself is not seen.
    """
    cwd_index = _SPAWN_EVENTS[event]
    cwd = args[cwd_index] if cwd_index is not None and len(args) > cwd_index else None
    base = os.getcwd()
    if isinstance(cwd, (str, bytes, os.PathLike)):
        base = os.path.abspath(os.fsdecode(cwd))
        for folder in folders:
            if _within(os.path.realpath(base), folder):
                return f"it would run inside {folder}, which holds credentials"
    spelled = [os.path.normcase(f).rstrip(os.sep) for f in folders]
    for word in _spawn_words(args[:cwd_index] if cwd_index is not None else args):
        expanded = os.path.expanduser(os.path.expandvars(word))
        lowered = os.path.normcase(expanded)
        for folder, norm in zip(folders, spelled):
            if norm + os.sep in lowered or lowered.endswith(norm):
                return f"it names {folder}, which holds credentials"
        if os.path.isabs(expanded) or os.sep in expanded or "/" in expanded:
            why = guarded_open_refusal(os.path.join(base, expanded), folders, ids)
            if why:
                return why
    return None


def guard_folders(folders: Sequence[str]) -> None:
    """Refuse every file open in *folders* for the rest of this process.

    Checked when the file is opened, so a path the script builds at run time
    is caught as well as one written in its code. A program the script starts
    is refused when its command line names a guarded file or it would run in a
    guarded folder. An audit hook can't be removed once added.

    Best effort, not a sandbox: a child process that builds the path itself,
    or native code loaded through ``ctypes``, is not seen. Approving a script
    is what decides whether it runs.
    """
    folders = [os.path.realpath(f) for f in folders if f]
    if not folders:
        return
    # A link made later shares an inode already listed here.
    ids = _file_ids(folders)

    def hook(event: str, args: tuple) -> None:
        if not args:
            return
        paths = _MOVE_EVENTS.get(event)
        if paths:
            # Copied or moved out, a file would open under a name the folder
            # check misses; moved in or deleted, the folder itself changes.
            why = guarded_open_refusal(args[0], folders, ids) or next(
                filter(None, (guarded_move_refusal(p, folders) for p in args[:paths])),
                None,
            )
            if why:
                raise PermissionError(
                    "GAIA does not let scripts copy, move, link or delete this "
                    f"file: {why}. Do it yourself if you need to."
                )
            return
        if event in _SPAWN_EVENTS:
            why = guarded_spawn_refusal(event, args, folders, ids)
            if why:
                raise PermissionError(
                    f"GAIA does not let scripts start this program: {why}. "
                    "Run it yourself if you need it."
                )
            return
        if event != "open":
            return
        why = guarded_open_refusal(args[0], folders, ids)
        if why:
            raise PermissionError(
                f"GAIA does not let scripts open this file: {why}. "
                "Open it yourself if you need its contents."
            )

    sys.addaudithook(hook)


def guard_folders_from_env() -> None:
    """Apply :func:`guard_folders` to the folders the tools named, if any."""
    named = os.environ.get(GUARDED_FOLDERS_ENV, "")
    guard_folders([f for f in named.split(os.pathsep) if f])


def run_python_file(argv: Optional[Sequence[str]] = None) -> int:
    """Run ``argv[0]`` as ``__main__`` with ``argv[1:]`` as its arguments.

    The tools' entry. Returns the exit status CPython would: 0, the script's
    ``sys.exit`` code, 1 after an uncaught exception (traceback on stderr), 2
    when the file cannot be opened.
    """
    argv = list(sys.argv[2:] if argv is None else argv)
    if not argv:
        print(f"usage: {RUN_PYTHON_FILE_FLAG} <script.py> [args ...]", file=sys.stderr)
        return 2
    guard_folders_from_env()
    if is_frozen():
        # A frozen interpreter ignores PYTHONIOENCODING, and the tools read UTF-8.
        _set_output_encoding("utf-8")
        _apply_utf8_mode()
    return _run_file(argv[0], argv[1:])


def run_interpreter(
    kind: str,
    target: str,
    args: Sequence[str],
    *,
    isolated: bool = False,
    utf8: bool = False,
) -> int:
    """Run one :func:`interpreter_request` the way ``python`` would, ``-I`` and ``-X utf8`` included."""
    global _ISOLATED
    _ISOLATED = isolated
    if isolated:
        _drop_user_import_paths()
    guard_folders_from_env()
    if is_frozen():
        # -X utf8 makes the standard streams UTF-8 too, unless PYTHONIOENCODING says otherwise.
        _set_output_encoding(os.environ.get("PYTHONIOENCODING") or ("utf-8" if utf8 else None))
        _apply_utf8_mode(force=utf8)
    if kind == "module":
        return _run_module(target, args)
    if kind == "code":
        return _run_code(target, args)
    return _run_file(target, args)


def dispatch(argv: Sequence[str]) -> Optional[int]:
    """Exit status when *argv* asks this binary to act as Python, else None."""
    if requests_run_python_file(argv):
        return run_python_file(argv[1:])
    request = interpreter_request(argv)
    if request is None:
        return None
    isolated, utf8 = interpreter_options(argv)
    return run_interpreter(*request, isolated=isolated, utf8=utf8)
