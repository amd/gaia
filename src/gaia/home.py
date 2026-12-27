# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Where GAIA keeps its on-disk state.

A leaf module — standard library only — so :mod:`gaia.logger`, which every
other module imports, can resolve the home without an import cycle.
:mod:`gaia.config` re-exports :func:`gaia_home`, :func:`default_gaia_home`
and :func:`devices_dir`.
"""

import os
import stat
from pathlib import Path
from typing import List, Optional

#: The Agent UI's chat data below the GAIA home: every chat's database, the
#: files attached to messages, and the copy of each document dragged into a
#: chat. Never granted as a folder: a chat opens only what is attached to it
#: (see ``PathValidator.chat_data_root_of``).
CHAT_DATA_SUBDIR = Path("chat")

#: Where the Agent UI keeps its copy of each document dragged into a chat.
DOCUMENT_COPIES_SUBDIR = CHAT_DATA_SUBDIR / "documents"


def env_path(raw: Optional[str]) -> Optional[Path]:
    """A path written in an environment variable; None when *raw* is unset or blank.

    A leading ``~``, then variables, are expanded. gaiacpp, the TUI, the desktop
    app and the npm package expand the same way, held to
    ``tests/fixtures/gaia_home_expand_cases.json``.
    """
    raw = (raw or "").strip()
    return Path(os.path.expandvars(os.path.expanduser(raw))) if raw else None


def gaia_home(*, runtime: bool = False) -> Path:
    """Return the directory that holds GAIA's on-disk state.

    Precedence:

    1. ``GAIA_HOME`` relocates the whole tree.
    2. ``GAIA_CONFIG_DIR`` for stores that follow the config directory.
    3. ``~/.gaia``.

    The daemon and its embedded server share one runtime. They follow
    ``GAIA_HOME`` across working directories, independent of config changes.
    """
    home = env_path(os.environ.get("GAIA_HOME"))
    if home is not None:
        return home.resolve() if runtime else home
    if not runtime:
        home = env_path(os.environ.get("GAIA_CONFIG_DIR"))
    return home or default_gaia_home()


def runtime_home() -> Path:
    """Where GAIA stores its embedded server and the Agent UI's attachments."""
    return gaia_home(runtime=True)


def default_gaia_home(user_home: Optional[Path] = None) -> Path:
    """Return the default GAIA directory under this user's or a child process's home."""
    return (Path.home() if user_home is None else user_home) / ".gaia"


def older_copy(path: Path) -> Path:
    """Where a version that ignored ``GAIA_HOME`` kept *path*, a file in the GAIA home."""
    try:
        return default_gaia_home() / path.relative_to(gaia_home())
    except ValueError:
        return path


def carried_over(path: Path) -> Path:
    """What to read for *path*: its older copy until the GAIA home has one.

    Always write to *path* itself.
    """
    older = older_copy(path)
    return older if older.exists() and not path.exists() else path


def tui_home() -> Path:
    """The TUI's folder: ``control.json`` and chat ``history/``.

    The TUI's own rule (``Dir`` in ``tui/internal/control/paths.go``):
    ``GAIA_TUI_HOME`` as given, else ``~/.gaia/tui``. ``GAIA_HOME`` does not
    move it.

    Raises:
        RuntimeError: When no home directory can be found.
    """
    override = os.environ.get("GAIA_TUI_HOME")
    return Path(override) if override else default_gaia_home() / "tui"


def devices_dir(home: Optional[Path] = None) -> Path:
    """The owner-only folder for paired devices: the listener's key, its
    certificate and the device table, under *home* (default: :func:`gaia_home`).
    """
    return (home or gaia_home()) / "devices"


def chat_data_dirs() -> List[Path]:
    """Every folder the Agent UI may keep chat data in, read at call time.

    With only ``GAIA_CONFIG_DIR`` set the database moves but attachments
    stay under ``~/.gaia``, so both folders are private.
    """
    dirs = [gaia_home() / CHAT_DATA_SUBDIR]
    if not (os.environ.get("GAIA_HOME") or "").strip():
        default = default_gaia_home() / CHAT_DATA_SUBDIR
        if default not in dirs:
            dirs.append(default)
    return dirs


#: Owner-only modes for GAIA's own data on Linux and macOS. Windows profiles
#: are already private to their account, so nothing is changed there.
PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600

#: Content stores below the GAIA home that are tightened on startup, besides
#: the home itself: chats, memory and logs.
_PRIVATE_CONTENT = (
    "chat",
    "documents",
    "sessions",
    "logs",
    "memory.db",
    "memory.db-wal",
    "memory.db-shm",
    "gaia.log",
)


def _posix() -> bool:
    return os.name != "nt"


def make_private_dir(path) -> Path:
    """Create *path* (and parents) and make it owner-only on POSIX.

    Only *path* itself is tightened; parents keep the mode they had, so a
    folder the user owns elsewhere is never changed.

    Raises:
        OSError: When the folder cannot be created or its mode cannot be set.
    """
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)
    if _posix() and not path.is_symlink():
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- PRIVATE_DIR_MODE is 0o700 by design
        os.chmod(path, PRIVATE_DIR_MODE)
    return path


def make_private_file(path) -> Path:
    """Create *path* empty if missing, owner-only on POSIX; tighten it if present.

    A symlink is left alone: changing its target's mode would reach outside
    GAIA's data.

    Raises:
        OSError: When the file cannot be created or its mode cannot be set.
    """
    path = Path(path)
    if not _posix():
        if not path.exists():
            path.touch()
        return path
    if path.is_symlink():
        return path
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE)
    except FileExistsError:
        _drop_group_and_other(path)
    else:
        os.close(fd)
    return path


def _drop_group_and_other(path: Path) -> bool:
    """Clear the group and other bits of *path*; True when it changed."""
    # A file deleted meanwhile (SQLite drops its journal) has no mode left to fix.
    try:
        st = os.lstat(path)
        if st.st_mode & 0o077 == 0:
            return False
        os.chmod(path, stat.S_IMODE(st.st_mode) & ~0o077)
    except FileNotFoundError:
        return False
    return True


def _tighten_tree(path: Path) -> List[Path]:
    """Owner-only for *path* and everything below it, never following links."""
    changed: List[Path] = []
    if path.is_symlink() or not path.exists():
        return changed
    if _drop_group_and_other(path):
        changed.append(path)
    if path.is_dir():
        for root, dirs, files in os.walk(path):
            for name in dirs + files:
                entry = Path(root) / name
                if entry.is_symlink():
                    continue
                if _drop_group_and_other(entry):
                    changed.append(entry)
    return changed


def harden_gaia_home() -> List[Path]:
    """Make GAIA's homes and their chat, memory and log stores owner-only.

    Runs once at startup on Linux and macOS, so an install made before GAIA
    tightened its data is fixed without the user doing anything. A home GAIA
    does not own (``GAIA_HOME`` pointed at a shared folder) is left as it is.
    Returns the paths whose mode changed.

    Raises:
        OSError: When a mode GAIA owns cannot be changed.
    """
    if not _posix():
        return []
    changed: List[Path] = []
    homes: List[Path] = []
    for resolve in (gaia_home, default_gaia_home):
        try:
            home = resolve()
        except RuntimeError:
            # No resolvable home: the logger already moved to a temp folder.
            continue
        if home not in homes:
            homes.append(home)
    for home in homes:
        try:
            st = os.lstat(home)
        except FileNotFoundError:
            continue
        if not os.path.isdir(home) or os.path.islink(home):
            continue
        if st.st_uid != os.getuid():  # pylint: disable=no-member
            continue
        if _drop_group_and_other(home):
            changed.append(home)
        for name in _PRIVATE_CONTENT:
            changed.extend(_tighten_tree(home / name))
        for rotated in home.glob("gaia.log.*"):
            changed.extend(_tighten_tree(rotated))
    return changed


def make_private_sqlite(db_path) -> Path:
    """Owner-only SQLite file, created before SQLite opens it.

    SQLite gives its ``-wal`` and ``-shm`` files the database file's mode, so
    creating the database owner-only covers them; existing ones are tightened
    here too.

    Raises:
        OSError: When a file cannot be created or its mode cannot be set.
    """
    db_path = Path(db_path)
    make_private_file(db_path)
    if _posix():
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(f"{db_path}{suffix}")
            if sidecar.exists() and not sidecar.is_symlink():
                _drop_group_and_other(sidecar)
    return db_path
