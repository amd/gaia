# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The OS fence a shell command runs in under workspace access.

Workspace access runs a command without asking only when the operating system
holds it to the workspace folders, so no program it starts can write past them.
Today that is bubblewrap (``bwrap``) on Linux. Inside the fence:

- only the workspace folders, the agent's scratch folder and a private
  ``/tmp`` can be written;
- nothing that runs code on its own can be changed, by the rules a file edit
  is held to (:func:`gaia.agents.base.console.edit_is_inside`): every hidden
  file and folder in the workspace (``.envrc``, ``.vscode``, ``.husky``,
  ``.github``), a folder on ``PATH``, a project's ``mcp_servers.json``, and in
  a git folder what git runs or reads programs from (``hooks``, ``config``, a
  worktree's ``commondir``).
  Those are mounted read-only; what a command creates at such a path is set
  aside once it exits (:class:`WorkspaceGuard`). Exceptions, searched by
  neither rule: ``node_modules``, folders marked as caches (``CACHEDIR.TAG``)
  and the hidden folders tools regenerate (:data:`REGENERATED`), which hold
  code only the person starts, like ``dist``;
- files can be read, except GAIA's own state, credential files and folders,
  the secrets GAIA hands its child processes, and the sockets that would let
  a command start a program outside the fence (the session and system bus,
  Docker, LXD, Incus, libvirt): ``/run`` is emptied;
- there is no network, only the command's own loopback;
- the command sees only its own processes.

So a fenced command can read most files but can send nothing anywhere, and
can change only files nothing runs unless the person does. macOS and Windows
have no fence GAIA has proven yet, so there a command asks as in Ask, and
:func:`unavailable_reason` says why.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Dict, Iterator, List, NamedTuple, Optional, Sequence, Set, Tuple

from gaia.agents.base.write_safety import (
    PROJECT_MCP_FILE,
    is_too_broad_folder,
    path_folders,
)
from gaia.logger import get_logger

logger = get_logger(__name__)

BWRAP = "bwrap"

#: A failed probe is re-run after this long, so installing bubblewrap needs no restart.
_RETRY_FAILED_PROBE_SECONDS = 60.0
_PROBE_TIMEOUT_SECONDS = 10.0

#: Files in the home folder that hold a password or token, or say where one is.
_HOME_SECRET_FILES = (
    (".netrc",),
    (".git-credentials",),
    (".Xauthority",),
    (".pypirc",),
    (".npmrc",),
    (".yarnrc.yml",),
    (".pgpass",),
    (".my.cnf",),
    (".s3cfg",),
    (".boto",),
    (".vault-token",),
    (".cargo", "credentials"),
    (".cargo", "credentials.toml"),
    (".gem", "credentials"),
    (".m2", "settings.xml"),
    (".gradle", "gradle.properties"),
    (".huggingface", "token"),
    (".cache", "huggingface", "token"),
)
#: Home folders of sign-in tokens, keys and browser sessions that are not in
#: ``SECRET_DIRECTORIES`` (which already holds ``.ssh``, ``.gnupg``, ``.aws``,
#: ``.azure``, ``.kube``, ``.docker`` and gcloud's).
_HOME_SECRET_FOLDERS = (
    (".config", "gh"),
    (".config", "glab-cli"),
    (".config", "hub"),
    (".config", "op"),
    (".config", "doctl"),
    (".config", "hcloud"),
    (".config", "rclone"),
    (".oci",),
    (".terraform.d",),
    (".password-store",),
    (".local", "share", "keyrings"),
    (".mozilla",),
    (".thunderbird",),
    (".config", "google-chrome"),
    (".config", "chromium"),
    (".config", "BraveSoftware"),
    (".config", "microsoft-edge"),
)
#: Sockets that start a program outside the fence when connected to.
_CONTROL_SOCKETS = ("/run/docker.sock", "/run/podman", "/run/user/{uid}")
#: Privileged local services that can act outside the fence for whoever
#: connects. Those under ``/run`` go with it (:data:`_RUN_FOLDERS`); these stay
#: hidden by name too, so a PC where ``/var/run`` is its own folder is covered.
_PRIVILEGED_SOCKETS = (
    "/var/snap/lxd/common/lxd/unix.socket",
    "/var/snap/lxd/common/lxd-user/unix.socket",
    "/var/lib/lxd/unix.socket",
    "/var/lib/incus/unix.socket",
    "/var/lib/incus/unix.socket.user",
    "/run/incus",
    "/run/libvirt",
    "/var/run/libvirt",
    "/run/dbus",
    "/var/run/dbus",
)
#: Emptied in the fence: they hold the sockets of the PC's services.
_RUN_FOLDERS = ("/run", "/var/run")
#: What in ``/run`` programs need to start, and holds no socket: NixOS keeps
#: its programs and their wrappers here; removable drives mount under ``media``.
_RUN_KEPT = (
    "/run/current-system",
    "/run/booted-system",
    "/run/wrappers",
    "/run/opengl-driver",
    "/run/opengl-driver-32",
    "/run/media",
)
#: Environment variables that point a program at one of those, or at the screen.
_UNSET_IN_FENCE = (
    "DBUS_SESSION_BUS_ADDRESS",
    "SSH_AUTH_SOCK",
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "DOCKER_HOST",
    "DBUS_SYSTEM_BUS_ADDRESS",
)

#: Hidden folders and files tools regenerate, which hold caches or build output
#: nothing runs unless the person starts that tool, like ``node_modules`` or
#: ``dist``: a fenced command may change them. A virtual environment is not one
#: of them: an editor or shell can activate it on its own.
REGENERATED = frozenset(
    {
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".hypothesis",
        ".coverage",
        ".eslintcache",
        ".nyc_output",
        ".parcel-cache",
        ".turbo",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".angular",
        ".docusaurus",
        ".astro",
        ".vite",
        ".ipynb_checkpoints",
        ".sass-cache",
        ".jekyll-cache",
        ".gradle",
        ".dart_tool",
        ".last-run.json",
    }
)
#: Installed packages: code the person runs on purpose, changed by installs and
#: builds wholesale, so not searched for hidden files.
_NOT_SEARCHED = frozenset({"node_modules"})
#: A folder holding this file marks itself as a cache (https://bford.info/cachedir/).
_CACHE_TAG = "CACHEDIR.TAG"
#: In a git folder, what git runs or reads the programs it runs from.
_GIT_RUNS = ("hooks", "config", "config.worktree", "commondir", "gitdir")
#: The workspace folders are searched before each fenced run; past this many
#: entries the run is not started, rather than started unguarded. The search
#: after the run has no limit: stopping it early would miss what the run made.
MAX_SEARCHED = 500_000

#: Why commands can't be fenced, as :func:`unavailable_code` names it.
UNSUPPORTED_OS = "unsupported_os"
NOT_INSTALLED = "not_installed"
BLOCKED = "blocked"

_probe_lock = threading.Lock()
_probe: Optional[Tuple[Optional[Tuple[str, str]], float]] = None


class FenceUnavailable(RuntimeError):
    """A fenced run was asked for on a PC that cannot fence one."""


def unavailable_reason() -> Optional[str]:
    """Why no command can be fenced on this PC, or None when one can.

    A sentence for the person: it names what is missing and how to get it.
    """
    found = _unavailable()
    return found[1] if found else None


def unavailable_code() -> Optional[str]:
    """:data:`UNSUPPORTED_OS`, :data:`NOT_INSTALLED` or :data:`BLOCKED`; None
    when commands can be fenced. For a front-end that words it itself."""
    found = _unavailable()
    return found[0] if found else None


def _unavailable() -> Optional[Tuple[str, str]]:
    """A working fence is remembered for the life of the process."""
    global _probe  # pylint: disable=global-statement
    with _probe_lock:
        if _probe is not None:
            found, checked = _probe
            fresh = time.monotonic() - checked < _RETRY_FAILED_PROBE_SECONDS
            if found is None or fresh:
                return found
        found = _probe_reason()
        _probe = (found, time.monotonic())
    if found is not None:
        logger.info("Workspace sandbox unavailable: %s", found[1])
    return found


def _probe_reason() -> Optional[Tuple[str, str]]:
    if not sys.platform.startswith("linux"):
        system = "macOS" if sys.platform == "darwin" else "Windows"
        return (
            UNSUPPORTED_OS,
            f"Commands ask as in Ask: GAIA has no sandbox for them on {system} yet.",
        )
    exe = shutil.which(BWRAP)
    if exe is None:
        return (
            NOT_INSTALLED,
            "Commands ask as in Ask: bubblewrap is not installed. Install it "
            "(for example `sudo apt install bubblewrap`) to run them in the "
            "workspace sandbox without asking.",
        )
    try:
        done = subprocess.run(
            [exe, *_namespace_args(), "--ro-bind", "/", "/", "--", "true"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return (
            BLOCKED,
            f"Commands ask as in Ask: bubblewrap could not be started ({exc}).",
        )
    if done.returncode != 0:
        detail = (done.stderr or "").strip().splitlines()
        return (
            BLOCKED,
            "Commands ask as in Ask: bubblewrap can't create a sandbox on this "
            f"PC ({detail[0] if detail else f'exit code {done.returncode}'}). "
            "Unprivileged user namespaces may be turned off.",
        )
    return None


def _namespace_args() -> List[str]:
    # Probed with the run's namespaces, so a PC that can't give a command its
    # own network can't fence one either.
    return ["--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-net"]


def _real(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


def _inside(path: str, folder: str) -> bool:
    try:
        return os.path.commonpath([path, folder]) == folder
    except ValueError:
        return False


def hidden_paths() -> List[str]:
    """What no fenced command may read, link-resolved, existing ones only.

    GAIA's home holds the Agent UI's token and the permission settings; a
    ``*_TOKEN_FILE`` variable names a token GAIA handed its children.
    """
    # Deferred: both import the agents package, which imports this module.
    from gaia.home import gaia_home
    from gaia.security import SECRET_DIRECTORIES

    home = os.path.expanduser("~")
    candidates = {str(gaia_home().absolute()), *SECRET_DIRECTORIES}
    candidates.update(os.path.join(home, *parts) for parts in _HOME_SECRET_FILES)
    candidates.update(os.path.join(home, *parts) for parts in _HOME_SECRET_FOLDERS)
    uid = os.getuid() if hasattr(os, "getuid") else 0
    candidates.update(path.format(uid=uid) for path in _CONTROL_SOCKETS)
    candidates.update(_PRIVILEGED_SOCKETS)
    for name in ("XDG_RUNTIME_DIR", "XAUTHORITY"):
        if os.environ.get(name, "").strip():
            candidates.add(os.environ[name])
    for name, value in os.environ.items():
        if name.upper().endswith("_TOKEN_FILE") and value.strip():
            candidates.add(value)
    return sorted({_real(path) for path in candidates if os.path.lexists(path)})


def usable_roots(roots: Sequence[str]) -> Tuple[str, ...]:
    """The workspace folders a fence can open for writing, link-resolved.

    Never a home folder or a drive root, never one inside a hidden path, and
    never a folder on ``PATH``: every file written there would run in place of
    a program, so it can't be opened and still keep that out.
    """
    hidden = hidden_paths()
    on_path = path_folders()
    usable = []
    for root in roots:
        if not root or is_too_broad_folder(root):
            continue
        real = _real(root)
        if not os.path.isdir(real) or any(_inside(real, h) for h in hidden):
            continue
        if os.path.normcase(real) in on_path:
            continue
        if real not in usable:
            usable.append(real)
    return tuple(usable)


def fenced_folder(cwd: str, roots: Sequence[str]) -> Optional[str]:
    """The workspace folder holding *cwd*, or None when it is outside every one."""
    real = _real(cwd)
    for root in usable_roots(roots):
        if _inside(real, root):
            return root
    return None


class _Mark(NamedTuple):
    """A code-running path as it was before a fenced run."""

    ident: Tuple[int, int]
    """``(st_dev, st_ino)``, which a rename keeps and a new file never shares."""
    link: Optional[str]
    """Its target when it is a symbolic link."""


class _Found(NamedTuple):
    paths: List[str]
    """Hidden entries, git's own files (and strays among them) and ``PATH``
    folders, existing or not."""
    gitdirs: List[str]
    """Git folders: a repository's ``.git``, a bare one, a submodule's, a worktree's."""
    caches: Set[str]
    """Folders tagged as caches, which were not searched."""
    unreadable: List[str]
    """Folders that could not be listed, so were not searched."""


def _missing(path: str) -> bool:
    """True when nothing is at *path*; False when something is, or it can't be told."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def _identity(path: str) -> Optional[_Mark]:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    link = None
    if stat.S_ISLNK(st.st_mode):
        try:
            link = os.readlink(path)
        except OSError:
            link = ""
    return _Mark((st.st_dev, st.st_ino), link)


def _is_gitdir(names: Set[str]) -> bool:
    """A git folder, told by what it holds: a repository's (or a bare one), a
    submodule's under ``.git/modules``, or a linked worktree's."""
    return "HEAD" in names and ({"objects", "refs"} <= names or "commondir" in names)


def _git_folders_in(gitdir: str, strays: List[str]) -> Iterator[str]:
    """*gitdir* and the git folders git keeps inside it: each submodule's (any
    depth under ``modules``) and each linked worktree's.

    Anything else under ``modules`` or ``worktrees`` goes to *strays*: git
    could take it up as a submodule's folder, hooks and all, the next time one
    of that name is added, so a fenced command may not leave one there.
    """
    yield gitdir
    for sub in ("modules", "worktrees"):
        yield from _git_folders_under(os.path.join(gitdir, sub), strays)


def _git_folders_under(folder: str, strays: List[str]) -> Iterator[str]:
    try:
        with os.scandir(folder) as it:
            entries = list(it)
    except OSError:
        return
    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            strays.append(entry.path)
            continue
        try:
            names = set(os.listdir(entry.path))
        except OSError:
            strays.append(entry.path)
            continue
        if _is_gitdir(names):
            yield from _git_folders_in(entry.path, strays)
            continue
        # A submodule named a/b sits a level deeper; a folder that leads to
        # no git folder at all is a stray.
        before = len(strays)
        found = list(_git_folders_under(entry.path, strays))
        if found:
            yield from found
        else:
            del strays[before:]
            strays.append(entry.path)


def _outermost_shut(folder: str, root: str) -> str:
    """The folder to name for *folder* that can't be listed: the outermost one
    from *root* down that its owner can't list or enter, since nothing below a
    folder that can't be entered can be found, or mounted, on its own."""
    path = root
    parts = os.path.relpath(folder, root).split(os.sep)
    for part in [""] + [p for p in parts if p not in ("", ".")]:
        path = os.path.join(path, part) if part else path
        if not os.access(path, os.R_OK | os.X_OK):
            return path
    return folder


def _search(
    roots: Sequence[str], caches: Optional[Set[str]] = None, capped: bool = True
) -> _Found:
    """Every path in *roots* a fenced command must not change, existing or not.

    The rules a file edit is held to (:func:`gaia.agents.base.console.edit_is_inside`):
    each hidden file or folder (searched no deeper: the whole of it counts), in
    each git folder what git runs or reads programs from, each
    ``mcp_servers.json``, and each ``PATH`` folder inside the workspace. Not
    searched: ``node_modules``, the hidden folders in :data:`REGENERATED`, and folders
    tagged as caches; after a run, *caches* are the ones found before it, so a
    tag the command wrote hides nothing. A folder that can't be listed is
    named in ``unreadable``.

    Raises:
        FenceUnavailable: *capped* and more than :data:`MAX_SEARCHED` entries
            to search.
    """
    found: List[str] = []
    gitdirs: List[str] = []
    tagged: Set[str] = set()
    unreadable: List[str] = []
    searched = 0
    for root in roots:
        stack = [root]
        while stack:
            folder = stack.pop()
            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                unreadable.append(_outermost_shut(folder, root))
                continue
            searched += len(entries)
            if capped and searched > MAX_SEARCHED:
                raise FenceUnavailable(
                    f"the workspace folders hold more than {MAX_SEARCHED:,} files, "
                    "too many to check before and after a sandboxed command for "
                    "files that run code on their own."
                )
            names = {e.name for e in entries}
            if folder != root:
                is_cache = (
                    folder in caches if caches is not None else _CACHE_TAG in names
                )
                if is_cache:
                    tagged.add(folder)
                    continue
            if _is_gitdir(names):
                gitdirs.extend(_git_folders_in(folder, found))
                continue
            for entry in entries:
                name = entry.name
                if name.startswith("."):
                    if name in REGENERATED or name.startswith(".coverage."):
                        continue
                    if name == ".git" and entry.is_dir(follow_symlinks=False):
                        gitdirs.extend(_git_folders_in(entry.path, found))
                    else:
                        found.append(entry.path)
                elif name.lower() == PROJECT_MCP_FILE:
                    found.append(entry.path)
                elif name not in _NOT_SEARCHED and entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
    for gitdir in gitdirs:
        found.extend(os.path.join(gitdir, name) for name in _GIT_RUNS)
    for folder in path_folders():
        if any(_inside(folder, root) for root in roots):
            found.append(folder)
    return _Found(
        found,
        gitdirs,
        caches if caches is not None else tagged,
        list(dict.fromkeys(unreadable)),
    )


def _outermost(paths: Sequence[str]) -> List[str]:
    """*paths* without those inside another of them."""
    kept: List[str] = []
    for path in sorted(set(paths), key=len):
        if not any(_inside(path, folder) for folder in kept):
            kept.append(path)
    return kept


class WorkspaceGuard:
    """Keeps a fenced command from leaving changed what runs code on its own.

    Built just before the run, it finds those paths in the workspace folders
    (:func:`_search`); :func:`command_argv` mounts the existing ones read-only,
    so the command can't write, delete or rename them. :meth:`settle`, called
    once the command has exited, searches again: whatever is now at such a
    path that wasn't there before (created, or swapped in after the command
    renamed the folder holding the original) is set aside, moved out of the
    workspace into GAIA's home, and an original the command moved is put back.
    Nothing is deleted, so a file another program wrote there while the
    command ran can still be found.
    """

    def __init__(self, roots: Sequence[str]):
        """Find what to guard in *roots*, the link-resolved workspace folders.

        Raises:
            FenceUnavailable: too many files to search (:data:`MAX_SEARCHED`).
        """
        self.roots = tuple(roots)
        found = _search(self.roots)
        self._caches = found.caches
        self._unreadable = set(found.unreadable)
        self._gitdirs = set(found.gitdirs)
        self.unverified: List[str] = []
        """Set by :meth:`settle`: paths it could not check or clear, which may
        still hold something that runs code on its own. Not empty means the
        run is unverified and the person must be told."""
        self._marks: Dict[str, Optional[_Mark]] = {}
        for path in [*found.paths, *found.gitdirs]:
            self._marks.setdefault(path, _identity(path))
        # What a link inside the workspace points to is what really runs.
        for path, mark in list(self._marks.items()):
            if mark is not None and mark.link is not None:
                target = _real(path)
                if any(_inside(target, root) for root in self.roots):
                    self._marks.setdefault(target, _identity(target))
        self._where: Optional[str] = None

    @property
    def read_only(self) -> List[str]:
        """The paths to mount read-only: every one found, but links (their
        targets are mounted instead) and git folders (git writes in them), and
        each folder that couldn't be searched, so a command can't open one up,
        plant something in it and shut it again."""
        return _outermost(
            [
                path
                for path, mark in self._marks.items()
                if mark is not None and mark.link is None and path not in self._gitdirs
            ]
            + sorted(self._unreadable)
        )

    def settle(self) -> Tuple[List[str], Optional[str]]:
        """Set aside what the command left at a code-running path.

        Returns ``(paths set aside, folder they went to)``. Never raises: a path
        that can't be moved is removed, and one that can't be either, or a
        folder that can't be searched, goes to :attr:`unverified`.
        """
        self.unverified = []
        found = self._search_after()
        # A new git folder that isn't hidden (a bare repository made by a
        # test) holds nothing the person runs by accident, as a file edit sees it.
        unhidden_new = [
            gitdir
            for gitdir in found.gitdirs
            if gitdir not in self._marks and not self._hidden(gitdir)
        ]
        candidates = {
            path
            for path in [*found.paths, *found.gitdirs, *self._marks]
            if not any(_inside(path, gitdir) for gitdir in unhidden_new)
        }
        # Only what was mounted can't have been freed, so only that keeps its
        # identity for sure: a link the command deleted may lend its inode
        # number to the file that replaced it.
        originals = {
            mark.ident: path
            for path, mark in self._marks.items()
            if mark is not None and mark.link is None
        }
        now_at: Dict[Tuple[int, int], str] = {}
        for path in candidates:
            mark = _identity(path)
            if mark is not None and mark.ident in originals:
                now_at.setdefault(mark.ident, path)
        set_aside: List[str] = []
        restore: List[str] = []
        for path in sorted(candidates, key=lambda p: (p.count(os.sep), p)):
            before = self._marks.get(path)
            now = _identity(path)
            if now is None and not _missing(path):
                self._open_to_owner(os.path.dirname(path))
                now = _identity(path)
                if now is None and not _missing(path):
                    self.unverified.append(path)
                    continue
            if now is None:
                if before is not None:
                    restore.append(path)
                continue
            if before is not None and now == before:
                continue
            if now.ident in originals:
                continue  # the person's own, moved here with a renamed folder
            if self._move_away(path):
                set_aside.append(path)
            else:
                self.unverified.append(path)
            if before is not None:
                restore.append(path)
        for path in restore:
            self._put_back(path, now_at)
        if self.unverified:
            logger.error(
                "Workspace sandbox could not check or clear %s after a run",
                ", ".join(self.unverified),
            )
        return set_aside, (self._where if set_aside else None)

    def _search_after(self) -> _Found:
        """Search every entry, however many. A folder the command made unlistable
        is opened to its owner and searched again; one that stays shut is
        :attr:`unverified`."""
        opened: Set[str] = set()
        while True:
            try:
                found = _search(self.roots, self._caches, capped=False)
            except OSError as exc:
                logger.error("Workspace sandbox search after a run failed: %s", exc)
                self.unverified.extend(self.roots)
                return _Found([], [], self._caches, [])
            shut = [f for f in found.unreadable if f not in self._unreadable]
            retry = [f for f in shut if f not in opened]
            if not retry:
                self.unverified.extend(shut)
                return found
            for folder in retry:
                opened.add(folder)
                self._open_to_owner(folder)

    def _open_to_owner(self, folder: str) -> None:
        """Give the owner back read, write and search on *folder* and each
        folder above it up to its workspace folder, where the run took them."""
        root = next((r for r in self.roots if _inside(folder, r)), None)
        if root is None:
            return
        chain = [folder]
        while chain[-1] != root:
            parent = os.path.dirname(chain[-1])
            if parent == chain[-1]:
                break
            chain.append(parent)
        for path in reversed(chain):
            try:
                st = os.lstat(path)
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                    return
                os.chmod(path, stat.S_IMODE(st.st_mode) | stat.S_IRWXU)
            except OSError as exc:
                logger.error("Could not open %s to check it (%s)", path, exc)
                return

    def _hidden(self, path: str) -> bool:
        for root in self.roots:
            if _inside(path, root):
                parts = os.path.relpath(path, root).split(os.sep)
                return any(part.startswith(".") for part in parts)
        return False

    def _move_away(self, path: str) -> bool:
        if self._where is None:
            from gaia.home import gaia_home  # deferred: gaia.home imports the agents

            stamp = time.strftime("%Y%m%d-%H%M%S")
            self._where = os.path.join(
                str(gaia_home()),
                "workspace-set-aside",
                f"{stamp}-{os.getpid()}-{id(self):x}",
            )
        root = next((r for r in self.roots if _inside(path, r)), os.path.dirname(path))
        dest = os.path.join(
            self._where, os.path.basename(root), os.path.relpath(path, root)
        )
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(path, dest)
            logger.warning("Workspace sandbox set aside %s (now %s)", path, dest)
            return True
        except OSError as exc:
            logger.error("Could not set aside %s (%s); removing it", path, exc)
        try:
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            else:
                os.unlink(path)
            return True
        except OSError as exc:
            logger.error("Could not remove %s either (%s)", path, exc)
            return False

    def _put_back(self, path: str, now_at: Dict[Tuple[int, int], str]) -> None:
        mark = self._marks.get(path)
        if mark is None or os.path.lexists(path):
            return
        if not os.path.isdir(os.path.dirname(path)):
            return  # its folder was renamed and not made again: it stays with it
        try:
            if mark.link is not None:
                os.symlink(mark.link, path)
                return
            moved = now_at.get(mark.ident)
            current = _identity(moved) if moved else None
            if moved and moved != path and current and current.ident == mark.ident:
                os.rename(moved, path)
        except OSError as exc:
            logger.error("Could not put %s back (%s)", path, exc)


def command_argv(
    command: str,
    cwd: str,
    roots: Sequence[str],
    withheld: Sequence[str] = (),
    scratch: Optional[str] = None,
    guard: Optional[WorkspaceGuard] = None,
) -> List[str]:
    """The argv that runs *command* with ``/bin/sh -c`` inside the fence.

    *withheld* are folders the user took back from the chat: hidden like
    credentials, even inside a workspace folder. *scratch* is the agent's own
    scratch folder, writable too: the agent writes there without asking, and a
    command must find what it wrote. *guard* says what to mount read-only;
    pass the one you :meth:`~WorkspaceGuard.settle` once the command exits,
    or what the command creates at a code-running path is never set aside.

    Raises:
        FenceUnavailable: no fence on this PC, *cwd* is outside the workspace,
            or the workspace is too large to guard.
    """
    reason = unavailable_reason()
    if reason is not None:
        raise FenceUnavailable(reason)
    writable = usable_roots(roots)
    if fenced_folder(cwd, writable) is None:
        raise FenceUnavailable(
            f"{cwd} is outside the workspace folders, so it can't run fenced."
        )
    argv = [
        shutil.which(BWRAP) or BWRAP,
        *_namespace_args(),
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
    ]
    # GAIA's own temp folder holds the secrets it hands its children.
    emptied = ["/tmp"]
    run_args, run_emptied, run_kept = _run_mounts()
    argv += run_args
    emptied += run_emptied
    temp = _real(tempfile.gettempdir())
    if not _inside(temp, "/tmp"):
        argv += ["--tmpfs", temp]
        emptied.append(temp)
    opened = list(writable)
    if scratch and os.path.isdir(scratch):
        opened.append(_real(scratch))
    for folder in opened:
        argv += ["--bind", folder, folder]
    if guard is None or set(guard.roots) != set(writable):
        guard = WorkspaceGuard(writable)
    # What keeps code-running paths and secrets out of reach, in mount order.
    # The flag is False for a path a hidden folder's mount already covers.
    protect: List[Tuple[str, List[str], bool]] = []
    for path in guard.read_only:
        protect.append((path, ["--ro-bind", path, path], True))
    # Last, so a workspace folder can never reopen what is hidden.
    hidden = sorted(
        {*hidden_paths(), *(_real(p) for p in withheld if os.path.lexists(p))}
    )
    # Programs expect the runtime folder to exist: it stays, empty, as before.
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    kept_empty = {_real(runtime)} if runtime else set()
    hidden_folders: List[str] = []
    for path in hidden:
        covered = any(_inside(path, folder) for folder in hidden_folders)
        # Gone with an emptied folder, unless a folder opened after it brought it back.
        reopened = any(_inside(path, folder) for folder in [*opened, *run_kept])
        emptied_with = any(_inside(path, folder) for folder in emptied)
        if emptied_with and not reopened and path not in kept_empty:
            continue
        if os.path.isdir(path):
            mount = ["--tmpfs", path]
            # Left writable when the temp folder must be made inside it.
            if not _inside(temp, path):
                mount += ["--remount-ro", path]
            if not covered:
                hidden_folders.append(path)
        else:
            mount = ["--ro-bind", "/dev/null", path]
        protect.append((path, mount, not covered))
    for _, mount, now in protect:
        if now:
            argv += mount
    # A temp folder inside a hidden one (TMPDIR under the runtime folder) is
    # mounted again on top, with any opened folder inside it and what that
    # folder's protection mounted over it.
    if any(_inside(temp, folder) for folder in hidden_folders):
        argv += ["--tmpfs", temp]
        rebound = [folder for folder in opened if _inside(folder, temp)]
        for folder in rebound:
            argv += ["--bind", folder, folder]
        for path, mount, _ in protect:
            if any(_inside(path, folder) for folder in rebound):
                argv += mount
    for name in _UNSET_IN_FENCE:
        argv += ["--unsetenv", name]
    argv += ["--chdir", _real(cwd), "--", "/bin/sh", "-c", command]
    return argv


def _run_mounts() -> Tuple[List[str], List[str], List[str]]:
    """Empty ``/run`` (and ``/var/run`` where it is its own folder), then bring
    back read-only what programs need from it: :data:`_RUN_KEPT` and each
    ``PATH`` folder under it.

    Returns ``(argv, emptied folders, folders brought back)``.
    """
    argv: List[str] = []
    emptied: List[str] = []
    for folder in _RUN_FOLDERS:
        if os.path.isdir(folder) and not os.path.islink(folder):
            argv += ["--tmpfs", folder]
            emptied.append(folder)
    kept: List[str] = []
    wanted = list(_RUN_KEPT)
    wanted += [
        os.path.normpath(folder)
        for folder in os.environ.get("PATH", "").split(os.pathsep)
        if os.path.isabs(folder)
    ]
    # Read-only stops writes, not connecting: a socket in a folder brought back
    # stays reachable unless :func:`hidden_paths` names it, which mounts last.
    for path in wanted:
        # Strictly inside: bringing back a whole emptied folder would undo it.
        if not any(_inside(path, f) and path != f for f in emptied):
            continue
        if any(_inside(path, folder) for folder in kept):
            continue
        if os.path.islink(path):
            try:
                argv += ["--symlink", os.readlink(path), path]
            except OSError as exc:
                logger.warning("Workspace sandbox left out %s (%s)", path, exc)
                continue
        elif os.path.isdir(path):
            argv += ["--ro-bind", _real(path), path]
        else:
            continue
        kept.append(path)
    return argv, emptied, kept


def reset_probe() -> None:
    """Forget the probe result. Tests only."""
    global _probe  # pylint: disable=global-statement
    with _probe_lock:
        _probe = None
