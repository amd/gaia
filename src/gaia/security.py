# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Security utilities for GAIA.
Handles path validation, user prompting, persistent allow-lists,
blocked path enforcement, write guardrails, and audit logging.
"""

import atexit
import contextlib
import datetime
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

from gaia.canonical_path import UncheckablePathError, canonical_path, is_off_this_pc
from gaia.home import chat_data_dirs, default_gaia_home, env_path
from gaia.utils.sizes import format_size
from gaia.utils.terminal import stdin_is_interactive

logger = logging.getLogger(__name__)

# Audit logger — separate from main logger for file operation tracking
audit_logger = logging.getLogger("gaia.security.audit")

# Old private name, still imported by tests.
_format_size = format_size


def ensure_audit_log_handler(cache_dir: Optional[Path] = None) -> None:
    """Attach the rotating audit-log handler once, creating the file if needed.

    Uses ``RotatingFileHandler`` (10 MB x 3 backups) so the audit log cannot
    grow unbounded on a developer's machine over months of use. Total cap:
    ~40 MB of audit history.
    """
    if audit_logger.handlers:
        return

    from logging.handlers import RotatingFileHandler

    from gaia.config import gaia_home

    cache_dir = cache_dir or (gaia_home() / "cache")
    cache_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        str(cache_dir / "file_audit.log"),
        maxBytes=10 * 1024 * 1024,  # 10 MB per file
        backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    audit_logger.addHandler(handler)
    audit_logger.setLevel(logging.INFO)


def audit_shell_command(
    command: str, cwd: str, segments: List[List[str]], mode: str
) -> None:
    """Record a shell command the agent executed, with its full arguments.

    Called on the bypass path, where the confirmation prompt is skipped: consent
    was granted in advance, which is exactly when this record is the only
    evidence of what the agent actually ran. Every pipeline/sequence segment is
    listed separately, so ``a && b`` is two auditable invocations rather than
    one opaque string.

    Arguments are recorded verbatim, so a secret passed on a command line lands
    in ``~/.gaia/cache/file_audit.log``. That is the trade the audit trail
    makes; treat the file as sensitive.
    """
    ensure_audit_log_handler()
    audit_logger.info(
        "SHELL | %s | cwd=%s | %s | segments=%s",
        mode,
        cwd,
        command,
        json.dumps(segments),
    )


# Opens the refusal for an out-of-scope path that turned out not to exist.
MISSING_REFUSAL_PREFIX = "Not found: "

# Maximum file size the agent is allowed to write (10 MB)
MAX_WRITE_SIZE_BYTES = 10 * 1024 * 1024

# Backups kept per edited file; older ones are removed as new ones land.
BACKUP_GENERATIONS = 5


class BackupError(RuntimeError):
    """A file that exists could not be backed up, so it must not be modified."""


# Sensitive file names that should never be written to by the agent
SENSITIVE_FILE_NAMES: Set[str] = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "credentials.json",
    "service_account.json",
    "secrets.json",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "authorized_keys",
    "known_hosts",
    "shadow",
    "passwd",
    "sudoers",
    "htpasswd",
    ".netrc",
    ".pgpass",
    ".my.cnf",
    "wallet.dat",
    "keystore.jks",
    ".npmrc",
    ".pypirc",
    # gaia.ui.api_token.TOKEN_FILE_NAME: the Agent UI's API token.
    "agent-ui-token",
}

# Never written, but free to read at exactly this path: the world-readable
# account list holds no secrets (password hashes live in ``shadow``).
PUBLIC_SYSTEM_FILES: Tuple[str, ...] = ("/etc/passwd",)

# Sensitive file extensions
SENSITIVE_EXTENSIONS: Set[str] = {
    ".pem",
    ".key",
    ".crt",
    ".cer",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
}

# Files whose contents run automatically — on the next login, the next shell, or
# the next git command. A write here is persistence, not a document edit, so it
# is the cleanest prompt-injection-to-code-execution step there is.
STARTUP_EXECUTION_FILE_NAMES: Set[str] = {
    # POSIX shells
    ".bashrc",
    ".bash_profile",
    ".bash_login",
    ".bash_logout",
    ".bash_aliases",
    ".profile",
    ".zshrc",
    ".zshenv",
    ".zprofile",
    ".zlogin",
    ".zlogout",
    ".kshrc",
    ".cshrc",
    ".tcshrc",
    ".login",
    ".logout",
    ".inputrc",
    "config.fish",
    # X11 / desktop session
    ".xinitrc",
    ".xprofile",
    ".xsession",
    ".xsessionrc",
    # PowerShell
    "profile.ps1",
    "microsoft.powershell_profile.ps1",
    "microsoft.vscode_profile.ps1",
    # git — aliases and hook paths in a config are executed by ordinary commands
    ".gitconfig",
    "gitconfig",
    # cron
    "crontab",
}

# Directory shapes whose *contents* execute regardless of file name: a git hook
# is `pre-commit` with no extension, an autostart entry is any `.desktop` file.
# Each entry is an ordered run of lowercase path segments to find in the path.
_STARTUP_EXECUTION_DIR_MARKERS: Tuple[Tuple[str, ...], ...] = (
    # Covers hooks/ and config alike; no agent file tool has business in here.
    (".git",),
    (".config", "autostart"),
    (".config", "systemd", "user"),
    ("launchagents",),
    ("launchdaemons",),
    ("windowspowershell",),
    ("documents", "powershell"),
    ("start menu", "programs", "startup"),
    # gaiacpp's settings file picks the model server and the key sent there.
    (".config", "gaiacpp"),
    ("appdata", "roaming", "gaiacpp"),
)


def _secret_directories() -> Set[str]:
    """Directories whose every file is a credential, whatever it is called.

    Returns:
        Normalized paths. Read-blocked wholesale — ``~/.ssh/config`` names hosts
        and key files, ``~/.aws/credentials`` is the key itself, and neither has
        a name the extension/name denylists would catch.
    """
    from gaia.home import devices_dir

    home = Path.home()
    candidates = [
        home / ".ssh",
        home / ".gnupg",
        home / ".aws",
        home / ".azure",
        home / ".kube",
        home / ".docker",
        home / ".config" / "gcloud",
        home / "AppData" / "Roaming" / "gcloud",
        # The paired-device listener's private key and the device table.
        devices_dir().absolute(),
        devices_dir(default_gaia_home()),
    ]
    return _with_resolved_forms(candidates)


def _with_resolved_forms(folders: Any) -> Set[str]:
    """Each folder as written and as its link-resolved canonical form.

    A path is judged by its canonical form, so a home folder reached through a
    link must be listed by where it really is as well.
    """
    forms = set()
    for folder in folders:
        forms.add(os.path.normpath(str(folder)))
        forms.add(_scope_root(folder))
    return forms


def _case_insensitive_paths() -> bool:
    """Windows and (by default) macOS open ``.SSH`` as ``.ssh``."""
    return platform.system() in ("Windows", "Darwin")


def _path_is_within(candidate: Path, parent: Path) -> bool:
    """Whether *candidate* is *parent* or sits underneath it.

    Args:
        candidate: An already-resolved path.
        parent: The directory to test containment against.

    Returns:
        True when candidate == parent or candidate is inside it.
    """
    norm_candidate = os.path.normpath(_normalize_macos_symlinks(str(candidate)))
    norm_parent = os.path.normpath(_normalize_macos_symlinks(str(parent)))
    if _case_insensitive_paths():
        norm_candidate, norm_parent = norm_candidate.lower(), norm_parent.lower()
    # A drive root or "/" already ends in a separator.
    prefix = norm_parent if norm_parent.endswith(os.sep) else norm_parent + os.sep
    return norm_candidate == norm_parent or norm_candidate.startswith(prefix)


def _startup_execution_reason(real_path: Path) -> Optional[str]:
    """Why writing *real_path* would plant code that runs on its own.

    Args:
        real_path: A symlink-resolved path.

    Returns:
        A reason naming what would execute it, or ``None`` when the path is an
        ordinary file.
    """
    if real_path.name.lower() in STARTUP_EXECUTION_FILE_NAMES:
        return (
            f"'{real_path.name}' is executed automatically when a shell, login "
            f"session or git command starts"
        )

    segments = [part.lower() for part in real_path.parts]
    for marker in _STARTUP_EXECUTION_DIR_MARKERS:
        span = len(marker)
        # The marker must appear as consecutive segments *above* the file itself.
        for start in range(0, max(0, len(segments) - span)):
            if tuple(segments[start : start + span]) == marker:
                return (
                    f"'{real_path}' is inside '{'/'.join(marker)}', whose files "
                    f"run or are read on their own (at login, on a git command, "
                    f"or when GAIA starts)"
                )
    return None


# Subdirectories of GAIA's state tree that hold user content rather than
# configuration. The Agent UI puts browser uploads here and makes them the
# session's allowed path, so blanket-blocking the tree would break "save this
# file" in a drag-and-drop session.
GAIA_STATE_USER_CONTENT_SUBDIRS: Set[str] = {
    "documents",
    "chat",
    "screenshots",
    "eval",
}


def _gaia_state_dirs() -> Set[str]:
    """Return every normalized path GAIA keeps its own state in.

    Returns:
        Set of normalized directory paths (``~/.gaia`` plus any relocation
        set via ``GAIA_CONFIG_DIR`` or ``GAIA_HOME``).
    """
    candidates = [default_gaia_home()]
    for env_var in ("GAIA_CONFIG_DIR", "GAIA_HOME"):
        override = env_path(os.environ.get(env_var))
        if override is not None:
            # The profile resolver already expanded user input. Keep its
            # directory stable when these roots are canonicalized later.
            candidates.append(override.absolute())
    return {os.path.normpath(str(c)) for c in candidates}


def _is_gaia_user_content(norm_path: str, state_dir: str) -> bool:
    """Whether *norm_path* is user content inside GAIA's state dir, not config.

    Args:
        norm_path: Normalized, symlink-resolved path being written to.
        state_dir: Normalized GAIA state directory containing it.

    Returns:
        True if the first path segment below *state_dir* is user content.
    """
    relative = norm_path[len(state_dir) :].lstrip("\\/")
    if not relative:
        return False
    first_segment = relative.replace("\\", "/").split("/", 1)[0].lower()
    return first_segment in GAIA_STATE_USER_CONTENT_SUBDIRS


def _is_gaia_state_dir(normalized: str) -> bool:
    """Whether *normalized* (macOS ``/private`` stripped) is one of GAIA's state dirs."""
    return any(
        os.path.normpath(_normalize_macos_symlinks(d)) == normalized
        for d in GAIA_STATE_DIRECTORIES
    )


#: The suffixes the image tool saves; nothing else in its folder is readable.
GENERATED_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})


def _get_blocked_directories() -> Set[str]:
    """Get platform-specific directories that should never be written to.

    Returns:
        Set of normalized directory path strings that are blocked for writes.
    """
    blocked = set()

    if platform.system() == "Windows":
        # Windows system directories
        windir = os.environ.get("WINDIR", r"C:\Windows")
        blocked.update(
            [
                os.path.normpath(windir),
                os.path.normpath(os.path.join(windir, "System32")),
                os.path.normpath(os.path.join(windir, "SysWOW64")),
                os.path.normpath(r"C:\Program Files"),
                os.path.normpath(r"C:\Program Files (x86)"),
                os.path.normpath(r"C:\ProgramData\Microsoft"),
                os.path.normpath(
                    os.path.join(os.environ.get("USERPROFILE", ""), ".ssh")
                ),
                os.path.normpath(
                    os.path.join(
                        os.environ.get("USERPROFILE", ""),
                        "AppData",
                        "Roaming",
                        "Microsoft",
                        "Windows",
                        "Start Menu",
                        "Programs",
                        "Startup",
                    )
                ),
            ]
        )
    else:
        # Unix/macOS system directories
        home = str(Path.home())
        blocked.update(
            [
                "/bin",
                "/sbin",
                "/usr/bin",
                "/usr/sbin",
                "/usr/lib",
                "/usr/local/bin",
                "/usr/local/sbin",
                "/etc",
                "/boot",
                "/sys",
                "/proc",
                "/dev",
                "/var/run",
                "/var/log",
                "/var/lib",
                "/var/spool",
                "/opt",
                os.path.join(home, ".ssh"),
                os.path.join(home, ".gnupg"),
                "/Library/LaunchDaemons",
                "/Library/LaunchAgents",
                os.path.join(home, "Library", "LaunchAgents"),
            ]
        )

    # GAIA's own state directories. Agent file tools must never rewrite the
    # config that decides which binaries GAIA launches (e.g. mcp_servers.json)
    # or which paths it trusts; GAIA's internals write here directly, not
    # through this class. GAIA_CONFIG_DIR / GAIA_HOME relocate the tree.
    blocked.update(str(d) for d in _gaia_state_dirs())

    # Remove empty strings from env var failures
    blocked.discard("")
    blocked.discard(os.path.normpath(""))

    return blocked


#: How long the list of credential files is reused. A link made later still
#: names a file already listed; only a file added to the folder waits for this.
SECRET_LINKS_TTL_S = 10.0

_secret_links_lock = threading.Lock()
_secret_links_cache: Dict[str, Any] = {"key": None, "at": 0.0, "ids": {}}


def _walk_secret_files(linked_only: bool) -> Dict[Tuple[int, int], Tuple[str, int]]:
    """``(device, inode)`` -> ``(folder, size)`` for the files in every credential folder."""
    ids: Dict[Tuple[int, int], Tuple[str, int]] = {}
    for folder in SECRET_DIRECTORIES:
        for current, _dirs, files in os.walk(folder):
            for name in files:
                try:
                    st = os.stat(os.path.join(current, name))
                except OSError:
                    continue  # removed or locked mid-walk; it can't be read either
                if not linked_only or st.st_nlink >= 2:
                    ids[(st.st_dev, st.st_ino)] = (folder, st.st_size)
    return ids


def _secret_links() -> Dict[Tuple[int, int], str]:
    """``(device, inode)`` -> folder, for every file in a credential folder."""
    key = frozenset(SECRET_DIRECTORIES)
    with _secret_links_lock:
        cache = _secret_links_cache
        if cache["key"] == key and time.monotonic() - cache["at"] < SECRET_LINKS_TTL_S:
            return cache["ids"]
        ids = {k: folder for k, (folder, _size) in _walk_secret_files(False).items()}
        cache.update(key=key, at=time.monotonic(), ids=ids)
        return ids


def linked_secret_files() -> Dict[Tuple[int, int], Tuple[str, int]]:
    """``(device, inode)`` -> ``(folder, size)``, for each credential file with a second name.

    Listed fresh, not from the cache, so a link made a moment ago is in it.
    A second name has the same size, so a folder-wide search looks up only
    the files whose size matches one of these.
    """
    return _walk_secret_files(linked_only=True)


def file_identity(path: Any) -> Optional[Tuple[int, int]]:
    """``(device, inode)`` of the regular file *path* names when it has a second name."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_nlink < 2:
        return None
    return (st.st_dev, st.st_ino)


def secret_folder_sharing(path: Any) -> Optional[str]:
    """The credential folder holding the same file as *path* under another name.

    A hard link is a second name for one file, so the folder check on the path
    alone misses it. Only files with more than one name are looked up.

    Args:
        path: Path of the file about to be read or written.

    Returns:
        The credential folder, or None when *path* is not a second name for
        one of its files.
    """
    identity = file_identity(path)
    return _secret_links().get(identity) if identity else None


def _real_path(path: Any) -> str:
    """The canonical form of a path a tool was handed; see :func:`canonical_path`.

    Raises:
        UncheckablePathError: *path* is not a file on this PC GAIA can judge.
    """
    return canonical_path(path)


def _scope_root(path: Any) -> str:
    """A configured folder (a scope or a protected root) in canonical form.

    A root GAIA cannot canonicalise, such as a folder redirected to a network
    share, keeps its resolved spelling: it only ever matches a path that was
    canonicalised itself, and those never leave this PC.
    """
    try:
        return canonical_path(path)
    except UncheckablePathError:
        return os.path.realpath(os.path.expanduser(os.fspath(path)))


# Pre-compute once at module load
BLOCKED_DIRECTORIES: Set[str] = _with_resolved_forms(_get_blocked_directories())
GAIA_STATE_DIRECTORIES: Set[str] = _with_resolved_forms(_gaia_state_dirs())
SECRET_DIRECTORIES: Set[str] = _secret_directories()


def protected_directory_of(path: Any) -> Optional[str]:
    """The system, credential or GAIA-state folder *path* resolves into, or None.

    No approval or full access opens these folders to the agent.
    """
    real = os.path.normpath(_normalize_macos_symlinks(_real_path(path)))
    for blocked_dir in sorted(BLOCKED_DIRECTORIES):
        normalized = os.path.normpath(_normalize_macos_symlinks(blocked_dir))
        if not _path_is_within(Path(real), Path(normalized)):
            continue
        if _is_gaia_state_dir(normalized) and _is_gaia_user_content(real, normalized):
            continue
        return blocked_dir
    for secret_dir in sorted(SECRET_DIRECTORIES):
        if _path_is_within(Path(real), Path(secret_dir)):
            return secret_dir
    return None


def secret_read_refusal(path: Any) -> str:
    """Why *path* holds secrets GAIA never reads back, or "" when it doesn't.

    The one copy of the read policy: a credential's file name, a certificate
    or key extension, or a place inside a credential folder.

    Raises:
        OSError, UncheckablePathError: When the path can't be resolved;
            callers fail closed.
    """
    real_path = Path(_real_path(path))
    file_name = real_path.name.lower()
    file_ext = real_path.suffix.lower()

    if file_name in {
        s.lower() for s in SENSITIVE_FILE_NAMES
    } and not is_public_system_file(str(real_path)):
        return (
            f"Read blocked: '{real_path.name}' holds credentials, keys or "
            f"secrets. Open it yourself if you need its contents — the "
            f"agent is not allowed to read it into the conversation."
        )

    if file_ext in SENSITIVE_EXTENSIONS:
        return (
            f"Read blocked: files with extension '{file_ext}' are "
            f"certificates or private keys. The agent is not allowed to "
            f"read them into the conversation."
        )

    for secret_dir in SECRET_DIRECTORIES:
        if _path_is_within(real_path, Path(secret_dir)):
            return (
                f"Read blocked: '{real_path}' is inside '{secret_dir}', "
                f"which holds credentials. The agent is not allowed to "
                f"read from it."
            )

    shared = secret_folder_sharing(real_path)
    if shared:
        return (
            f"Read blocked: '{real_path}' is the same file as one inside "
            f"'{shared}', which holds credentials. The agent is not "
            f"allowed to read it."
        )
    return ""


#: Added to a refusal of an operating-system file (the hosts file, /etc).
_ADMIN_ONLY = (
    " It is an operating-system file, which takes administrator rights that "
    "GAIA never uses, even when the user says yes. Don't try another way. Tell "
    "the user exactly what to do and how to do it themselves as administrator."
)


def _is_os_file(path: Path) -> bool:
    """Whether *path* is in a system folder, not GAIA's state or the user's home."""
    blocked = protected_directory_of(path)
    if blocked is None or blocked in SECRET_DIRECTORIES:
        return False
    normalized = os.path.normpath(blocked)
    if normalized in GAIA_STATE_DIRECTORIES:
        return False
    return not _path_is_within(Path(normalized), Path.home())


def is_public_system_file(path: str) -> bool:
    """Whether *path* resolves to exactly a :data:`PUBLIC_SYSTEM_FILES` entry.

    Only an absolute path counts, and never on Windows, which has no such file.
    """
    if os.name == "nt" or not os.path.isabs(path):
        return False
    try:
        real = os.path.realpath(path)
        public = {os.path.realpath(p) for p in PUBLIC_SYSTEM_FILES}
    except (OSError, ValueError) as exc:
        logger.debug("Not judged public (%s)", type(exc).__name__)
        return False
    return real in public


def is_credential_file_name(name: str) -> bool:
    """Whether a file called *name* is one the read tools refuse by name.

    The same names and extensions as :meth:`PathValidator.is_read_blocked`.
    """
    lowered = name.lower()
    return (
        lowered in {n.lower() for n in SENSITIVE_FILE_NAMES}
        or os.path.splitext(lowered)[1] in SENSITIVE_EXTENSIONS
    )


def names_credential_file(word: str) -> bool:
    """Whether *word*, read as a path, names a credential file.

    A word with a folder in it is judged by its last part. A bare word must
    look like a file name: ``passwd`` is also a getent database and ``.a.key``
    a JSON field, so those count only when such a file is really there.
    """
    # '\' separates folders on Windows only; elsewhere '\.env' is a regex.
    separators = "/\\" if os.name == "nt" else "/"
    stripped = word.rstrip(separators)
    name = re.split(f"[{re.escape(separators)}]", stripped)[-1].lower()
    if not name:
        return False
    if name != stripped.lower():
        return is_credential_file_name(name)
    if name in {n.lower() for n in SENSITIVE_FILE_NAMES}:
        return "." in name
    ext = os.path.splitext(name)[1]
    return ext in SENSITIVE_EXTENSIONS and not name.startswith(".")


def credential_file_read(word: str, cwd: str) -> Optional[str]:
    """The credential file *word* reads from *cwd*, or None.

    By name for what the word says, and by the real file for what it is: a
    ``notes.txt`` symlinked to ``.env``, or hard-linked to a file in a
    credential folder, reads that file. A folder is not a file, so a
    virtualenv called ``.env`` stays listable.
    """
    if not word or "://" in word:
        return None
    expanded = os.path.expandvars(os.path.expanduser(word))
    for spelling in dict.fromkeys((word, expanded)):
        if is_off_this_pc(spelling):
            if names_credential_file(spelling):
                return spelling
            continue
        try:
            target = Path(cwd).joinpath(spelling)
            present = os.path.lexists(target)
            is_dir = present and os.path.isdir(target)
            real = os.path.realpath(target) if present else ""
        except (OSError, ValueError) as exc:
            logger.debug("Not a file on disk (%s)", type(exc).__name__)
            present, is_dir, real = False, False, ""
        if is_dir or (present and is_public_system_file(real)):
            continue
        if names_credential_file(spelling):
            return spelling
        if present and is_credential_file_name(os.path.basename(real)):
            return real
        if present and secret_folder_sharing(real):
            return real
    return None


def _normalize_macos_symlinks(path_str: str) -> str:
    """Strip the macOS ``/private/`` prefix so symlinked system dirs match.

    On macOS, ``/etc``, ``/var``, ``/tmp`` etc. are symlinks into ``/private``.
    ``os.path.realpath`` resolves them to the ``/private`` form, but the
    :data:`BLOCKED_DIRECTORIES` / allowlist sets use the unprefixed form.
    Without this normalization, ``/etc/foo.conf`` (realpath
    ``/private/etc/foo.conf``) would never match ``/etc`` in either set.

    Args:
        path_str: An absolute realpath string.

    Returns:
        Same string with a leading ``/private`` stripped, if present.
    """
    if path_str.startswith("/private/"):
        return path_str[len("/private") :]
    return path_str


# A copy of a refused file is the same data: the model must ask, not relocate it.
_NO_WORKAROUND = (
    " Do not copy, move or convert it to another location to get around this."
)

# Folders a denial of the whole home folder offers instead, when they exist.
_USER_FOLDER_NAMES = (
    "Desktop",
    "Documents",
    "Downloads",
    "Movies",
    "Music",
    "Pictures",
    "Videos",
)


def _system_temp_roots() -> Set[str]:
    """Shared temp directories, which stay out of every agent's scope."""
    return {tempfile.gettempdir(), "/tmp", "/var/tmp"}


#: Tries at making a scratch directory that others keep deleting.
_PRIVATE_DIR_TRIES = 20


def _make_private_dir(path: Path, marker: Optional[str] = None) -> None:
    """Create *path* private, or confirm the existing one is ours to use.

    It is also marked as just used, so another process's stale sweep keeps it,
    and *marker*, if given, becomes its ``.gitignore``. Another GAIA process on
    the same project may delete the directory between any two steps; it is then
    made again.

    Raises:
        OSError: If *path* exists but is a link, not a directory, or (POSIX)
            owned by another user, or cannot be created.
    """
    for attempt in range(1, _PRIVATE_DIR_TRIES + 1):
        try:
            _claim_private_dir(path)
            if marker is not None:
                (path / ".gitignore").write_text(marker, encoding="utf-8")
            os.utime(path)
            return
        except (FileNotFoundError, FileExistsError):
            # A missing parent, or a file in its place, is not such a deletion.
            try:
                in_its_place = stat.S_IFMT(os.lstat(path).st_mode)
            except FileNotFoundError:
                in_its_place = None
            if (
                attempt == _PRIVATE_DIR_TRIES
                or in_its_place not in (None, stat.S_IFDIR)
                or not path.parent.is_dir()
            ):
                raise


def _claim_private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise OSError(f"{path} is not a directory")
    # getuid is POSIX-only; the hasattr guard keeps Windows off this path.
    if (
        hasattr(os, "getuid")
        and info.st_uid != os.getuid()  # pylint: disable=no-member
    ):
        raise OSError(f"{path} is owned by another user")


SCRATCH_PREFIX = "gaia-scratch-"


def is_scratch_path(path: Path) -> bool:
    """True when *path* lies in an agent scratch directory: under the temp
    dir, or one GAIA made in a chat's folder."""
    if is_off_this_pc(path):
        return False
    temp = Path(tempfile.gettempdir()).resolve()
    return any(
        (parent.parent == temp and parent.name.startswith(SCRATCH_PREFIX))
        or (parent.name == FOLDER_SCRATCH_NAME and _made_by_gaia(parent))
        for parent in Path(path).resolve().parents
    )


def stable_scratch_dir(anchor: str) -> Path:
    """The agent's scratch directory for *anchor* (a project), the same every session.

    A random name per process put a different path into every session's system
    prompt, so a backend's cached prompt prefix never matched across sessions.
    The name is derived from the user and the project instead. A predictable name
    under a shared temp dir must not be an invitation: the directory is created
    private, and one that already exists but is not a directory this user owns is
    refused, loudly, in favour of a fresh private one.

    The same path is handed to every agent on *anchor*, so several chats in one
    long-lived process share it: take it with :func:`acquire_scratch_dir` and
    give it back with :func:`release_scratch_dir`, which says when it is safe to
    delete.
    """
    owner = (
        str(os.getuid()) if hasattr(os, "getuid") else os.environ.get("USERNAME", "")
    )
    digest = hashlib.sha1(
        f"{owner}:{Path(anchor).resolve()}".encode("utf-8"), usedforsecurity=False
    ).hexdigest()[:12]
    path = Path(tempfile.gettempdir()) / f"{SCRATCH_PREFIX}{digest}"
    try:
        _make_private_dir(path)
    except OSError as exc:
        fallback = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX))
        logger.warning(
            "Scratch directory %s is unusable (%s); using %s for this session",
            path,
            exc,
            fallback,
        )
        return fallback
    return path


_scratch_holders: Dict[str, int] = {}
# Allocations during the sweep can trigger an agent finalizer on this same
# thread. Its release_scratch_dir must be able to drop the hold before exit.
_scratch_lock = threading.RLock()
_scratch_swept = False
_scratch_sweeper: Optional[threading.Thread] = None

#: A scratch folder no run has written to for this long belongs to no live run.
SCRATCH_STALE_SECONDS = 24 * 3600


def _scratch_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _last_activity(path: str) -> float:
    """The newest mtime of *path* and the entries directly in it."""
    newest = os.lstat(path).st_mtime
    with os.scandir(path) as entries:
        for entry in entries:
            newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
    return newest


def sweep_stale_scratch_dirs() -> int:
    """Remove this user's scratch folders untouched for a day; how many went.

    A run that ended without ``cleanup()`` (the app was closed, the process was
    killed) left its folder behind. One this process holds is kept whatever its
    age, and one another live process still uses is re-created on its next run
    (:func:`ensure_scratch_dir`).
    """
    temp = tempfile.gettempdir()
    cutoff = datetime.datetime.now().timestamp() - SCRATCH_STALE_SECONDS
    removed, failures = 0, []
    with os.scandir(temp) as entries:
        candidates = [
            entry.path
            for entry in entries
            if entry.name.startswith(SCRATCH_PREFIX)
            and entry.is_dir(follow_symlinks=False)
        ]
    for path in candidates:
        with _scratch_lock:
            if _scratch_key(Path(path)) in _scratch_holders:
                continue
        try:
            info = os.lstat(path)
            if (
                hasattr(os, "getuid")
                and info.st_uid != os.getuid()  # pylint: disable=no-member
            ):
                continue
            if _last_activity(path) > cutoff:
                continue
            shutil.rmtree(path)
            removed += 1
        except FileNotFoundError:
            continue
        except OSError as exc:
            failures.append(f"{path}: {exc}")
    if removed:
        logger.info("Removed %d stale scratch folder(s) from %s", removed, temp)
    if failures:
        logger.warning(
            "Could not remove %d stale scratch folder(s), first: %s",
            len(failures),
            failures[0],
        )
    return removed


def _sweep_in_background() -> None:
    try:
        sweep_stale_scratch_dirs()
    except OSError as exc:
        logger.warning("Stale scratch folder sweep failed: %s", exc)


def _remove_held_scratch_dirs() -> None:
    """At exit: remove every scratch folder this process still holds."""
    with _scratch_lock:
        held = list(_scratch_holders)
        _scratch_holders.clear()
    for path in held:
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("Could not remove scratch folder %s at exit: %s", path, exc)


atexit.register(_remove_held_scratch_dirs)


def acquire_scratch_dir(anchor: str) -> Path:
    """:func:`stable_scratch_dir` for *anchor*, counted as held by one more agent.

    Every chat in a long-lived sidecar that shares a project shares this path,
    so one chat's cleanup must not delete it while another is still using it.
    The first call in a process also clears stale folders, off the caller's
    thread.
    """
    global _scratch_swept, _scratch_sweeper
    path = stable_scratch_dir(anchor)
    with _scratch_lock:
        key = _scratch_key(path)
        _scratch_holders[key] = _scratch_holders.get(key, 0) + 1
        start_sweep = not _scratch_swept
        _scratch_swept = True
    if start_sweep:
        _scratch_sweeper = threading.Thread(
            target=_sweep_in_background, name="gaia-scratch-sweep", daemon=True
        )
        _scratch_sweeper.start()
    return path


#: The scratch folder's name inside a chat's own folder.
FOLDER_SCRATCH_NAME = ".gaia-scratch"


#: What GAIA writes to ``.gitignore`` in a scratch folder it makes in a chat's
#: folder: git ignores the folder, and GAIA knows the folder is its own.
_FOLDER_SCRATCH_MARKER = (
    "# Made by GAIA for throwaway files; removed when the chat closes.\n*\n"
)


def _made_by_gaia(path: Path) -> bool:
    """Whether *path* is a scratch folder GAIA made, by its marker."""
    try:
        marker = (path / ".gitignore").read_text(encoding="utf-8")
    except OSError:
        return False
    return marker == _FOLDER_SCRATCH_MARKER


def acquire_folder_scratch_dir(folder: str) -> Path:
    """A scratch directory inside *folder*, counted as held like the temp one.

    Throwaway files the agent writes in its chat's folder stay in scope, so
    running or reading them later raises no "outside this chat" prompt. The
    directory is ignored by git and removed when the last agent lets go of it
    (:func:`release_scratch_dir`).

    Raises:
        OSError: If *folder* is missing, the directory cannot be made private,
            or a ``.gaia-scratch`` GAIA didn't make is already there.
    """
    path = Path(folder).resolve() / FOLDER_SCRATCH_NAME
    # It is deleted on close, so one GAIA didn't make is never taken over.
    if (path.exists() or path.is_symlink()) and not _made_by_gaia(path):
        raise OSError(f"{path} already exists and was not made by GAIA")
    _make_private_dir(path, marker=_FOLDER_SCRATCH_MARKER)
    with _scratch_lock:
        key = _scratch_key(path)
        _scratch_holders[key] = _scratch_holders.get(key, 0) + 1
    return path


def release_scratch_dir(path: Path) -> bool:
    """Give back one hold on *path*; True when no agent in this process holds it.

    A path never acquired (or already fully released) answers True, so a
    caller that set the directory up by hand still cleans it up.
    """
    with _scratch_lock:
        key = _scratch_key(path)
        held = _scratch_holders.get(key, 0)
        if held <= 1:
            _scratch_holders.pop(key, None)
            return True
        _scratch_holders[key] = held - 1
        return False


def ensure_scratch_dir(path: Path) -> bool:
    """Make sure *path* exists before anything runs in it.

    The directory lives in the shared temp folder, so it can vanish under a
    live agent: another GAIA process on the same project cleaned it up, or a
    temp cleaner (Storage Sense, ``systemd-tmpfiles``) swept it. Re-creating it
    is safe — it holds only throwaway files — and keeps the path the system
    prompt already names.

    Returns:
        True if it had to be re-created, False if it was already there.

    Raises:
        OSError: If it cannot be re-created as a private directory this user
            owns.
    """
    path = Path(path)
    if path.is_dir() and not path.is_symlink():
        return False
    _make_private_dir(
        path,
        marker=_FOLDER_SCRATCH_MARKER if path.name == FOLDER_SCRATCH_NAME else None,
    )
    logger.warning("Scratch directory %s had been deleted; re-created it", path)
    return True


#: Narrows every agent's file scope for one run; see :func:`env_allowed_paths`.
ALLOWED_PATHS_ENV = "GAIA_ALLOWED_PATHS"

_ALLOWED_PATHS_DOCS = "https://amd-gaia.ai/docs/reference/cli#narrowing-file-access"

_warned_scope_entries: Set[Tuple[str, Tuple[str, ...]]] = set()


class AllowedPathsEnvError(ValueError):
    """``GAIA_ALLOWED_PATHS`` holds a value that cannot be used as a scope."""


def env_allowed_paths() -> Optional[List[Path]]:
    """The folders ``GAIA_ALLOWED_PATHS`` confines this process's agents to.

    The variable holds absolute paths separated by ``os.pathsep`` (``;`` on
    Windows, ``:`` elsewhere). It can only narrow: every ``PathValidator``
    intersects its own scope with this list, so an entry outside the agent's
    default scope adds nothing. The agent's scratch directory stays allowed.

    It confines GAIA's file tools and the path checks on shell commands. It
    does not confine code those tools run — a ``run_python`` script or shell
    command can still open any file the OS user can read. Isolation from that
    needs OS-level separation (another user account, a container or a VM).

    Returns:
        The resolved entries, or None when the variable is unset.

    Raises:
        AllowedPathsEnvError: When the value is empty, or an entry is empty,
            relative, or does not exist.
    """
    raw = os.environ.get(ALLOWED_PATHS_ENV)
    if raw is None:
        return None
    problems: List[str] = []
    roots: List[Path] = []
    for position, entry in enumerate(raw.split(os.pathsep), start=1):
        entry = entry.strip()
        if not entry:
            problems.append(f"entry {position} is empty")
        elif not Path(entry).is_absolute():
            problems.append(f"'{entry}' is not an absolute path")
        elif not os.path.exists(entry):
            problems.append(f"'{entry}' does not exist")
        else:
            roots.append(Path(os.path.realpath(entry)))
    if problems:
        raise AllowedPathsEnvError(
            f"{ALLOWED_PATHS_ENV}={raw!r} cannot be used: {'; '.join(problems)}. "
            f"Set it to existing absolute folders separated by '{os.pathsep}', or "
            f"unset it to use the agent's default scope. See {_ALLOWED_PATHS_DOCS}"
        )
    return roots


def _dedupe_paths(paths: List[Path]) -> List[Path]:
    seen: Set[str] = set()
    unique: List[Path] = []
    for path in paths:
        key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _intersect_scopes(
    scope: Any, ceiling: List[Path], *, warn: bool = True
) -> List[Path]:
    """The part of *scope* that also lies inside *ceiling*.

    Each pair keeps the narrower of the two when one contains the other, and
    nothing when they are disjoint. Ceiling entries that meet no scope entry
    are logged once: they can never widen what the agent may touch.
    """
    granted = [Path(_scope_root(p)) for p in scope]
    kept: List[Path] = []
    for limit in ceiling:
        met = False
        for root in granted:
            if _path_is_within(root, limit):
                kept.append(root)
                met = True
            elif _path_is_within(limit, root):
                kept.append(limit)
                met = True
        if not met and warn:
            key = (str(limit), tuple(sorted(str(g) for g in granted)))
            if key not in _warned_scope_entries:
                _warned_scope_entries.add(key)
                logger.warning(
                    "%s entry '%s' is outside the agent's scope %s and is "
                    "ignored: the setting can only narrow file access, never widen it.",
                    ALLOWED_PATHS_ENV,
                    limit,
                    [str(g) for g in granted],
                )
    return _dedupe_paths(kept)


def narrow_allowed_paths(
    paths: Optional[List[Any]], *, warn: bool = True
) -> Optional[List[str]]:
    """*paths* narrowed by ``GAIA_ALLOWED_PATHS``, or unchanged when it is unset.

    ``None`` stands for the validator default, the working directory; once
    narrowed, the result is an explicit scope, so grants persisted by the
    interactive CLI are no longer merged in.

    Args:
        paths: An agent's configured ``allowed_paths``.
        warn: Log the setting's entries that fall outside *paths*.

    Returns:
        The narrowed list, or *paths* itself when the variable is unset.

    Raises:
        AllowedPathsEnvError: When the variable holds an invalid value.
    """
    ceiling = env_allowed_paths()
    if ceiling is None:
        return paths
    base = [Path.cwd()] if paths is None else paths
    return [str(p) for p in _intersect_scopes(base, ceiling, warn=warn)]


def read_block(path: str) -> Tuple[bool, str]:
    """Whether *path* holds secrets GAIA must not read back, in any chat.

    The allowlist answers "is this in scope"; it cannot answer "is this a
    private key". Being inside an allowed directory has never made
    ``id_rsa`` or ``.env`` safe to read into a prompt that a model — and
    whatever the model is told to do with it — then sees.

    Args:
        path: File path to check for read permission.

    Returns:
        Tuple of (is_blocked, reason). If blocked, reason explains why.
    """
    try:
        reason = secret_read_refusal(path)
        return (bool(reason), reason)
    except UncheckablePathError as e:
        return (True, f"Read blocked: {e}")
    except Exception as e:
        logger.error(f"Error checking read block for {path}: {e}")
        # Fail-closed: refuse if we can't determine safety.
        return (True, f"Read blocked: unable to validate path safety: {e}")


def _chat_data_root(real_path: Path) -> Optional[Path]:
    """The chat data folder an already-resolved *real_path* is in, or None."""
    for folder in chat_data_dirs():
        root = Path(_scope_root(folder.absolute()))
        if _path_is_within(real_path, root):
            return root
    return None


class PathValidator:
    """
    Validates file paths against an allowed list, with user prompting for exceptions.
    Persists allowed paths to ~/.gaia/cache/allowed_paths.json.

    An allowed path may be a directory *or* a single file — callers deriving a
    scope from user-attached documents should grant the files, never the folders
    they happen to sit in.

    Security features:
    - Allowlist-based path access control
    - Blocked directory enforcement for writes (system dirs, .ssh, etc.)
    - Sensitive file protection (.env, credentials, keys) on reads and writes
    - Login/startup-execution file protection (shell rc, autostart, git hooks)
    - Write size limits
    - Overwrite confirmation prompting
    - Audit logging for all file mutations
    - Symlink resolution (TOCTOU prevention)
    """

    def __init__(
        self,
        allowed_paths: Optional[List[str]] = None,
        on_prompt_start: Optional[Callable[[], None]] = None,
        on_prompt_end: Optional[Callable[[], None]] = None,
        interactive_check: Optional[Callable[[], bool]] = None,
    ):
        """
        Initialize PathValidator.

        Args:
            allowed_paths: The scope for this validator. ``None`` means "no scope
                supplied" and defaults to the CWD plus any paths the interactive
                CLI previously persisted. An explicit list — including an empty
                one — is the whole scope: a host that computes a per-session
                allowlist gets exactly what it asked for, and an empty list
                denies everything rather than silently widening to the CWD.
            on_prompt_start: Optional callback invoked before prompting the
                user for input (e.g. to pause a progress spinner).
            on_prompt_end: Optional callback invoked after user input is
                collected (e.g. to resume a progress spinner).
            interactive_check: Optional predicate answering "is the *requester*
                reachable on this process's stdin?". A TTY alone does not mean
                yes — a server launched from a terminal has one, but its users
                are on HTTP. Evaluated per prompt, so a host that swaps the
                agent's console mid-session is honoured.

        Raises:
            AllowedPathsEnvError: When ``GAIA_ALLOWED_PATHS`` is set to an
                invalid value. When it is valid, the scope is intersected with
                it and every later grant is held to it (see
                :func:`env_allowed_paths`).
        """
        from gaia.config import gaia_home

        self._env_scope: Optional[List[Path]] = env_allowed_paths()
        self.allowed_paths: Set[Path] = set()
        # Readable but never writable, e.g. a loaded skill's own folder. GAIA's
        # transcripts are here unless the environment confines this session.
        self.read_only_paths: Set[Path] = set()
        if self._env_scope is None:
            self.read_only_paths.add(
                Path(_scope_root(gaia_home().absolute() / "transcripts"))
            )
        # Readable folders whose scripts may also be run, e.g. a loaded skill's
        # ``scripts/``. Never writable.
        self.runnable_paths: Set[Path] = set()
        # Folders the user took away from this chat: refused, never prompted for.
        self.withheld_paths: Set[Path] = set()
        # Those that were files when withheld: a document taken off the chat.
        self._withheld_files: Set[Path] = set()
        self.scratch_dir: Optional[Path] = None

        # A host-supplied scope must not union with the machine-global grants the
        # CLI's "[a]lways" writes — that turned one user's one-off approval into
        # standing access for every later Agent UI session.
        self._use_persisted_grants = allowed_paths is None

        if allowed_paths is None:
            self.allowed_paths.add(Path.cwd().resolve())
        else:
            for p in allowed_paths:
                self.allowed_paths.add(Path(p).resolve())

        # Setup cache directory
        self.cache_dir = gaia_home() / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.config_file = self.cache_dir / "allowed_paths.json"

        # Audit log file
        self._setup_audit_logging()

        # Prompt lifecycle callbacks (used to pause spinners / progress
        # indicators that would otherwise race with ``input()`` on stdout).
        self._on_prompt_start = on_prompt_start
        self._on_prompt_end = on_prompt_end
        self._interactive_check = interactive_check
        self._access_prompt: Optional[Callable[[Path], bool]] = None
        self._access_declines: Optional[Callable[[Path], bool]] = None
        # Paths whose access prompt the user answered "no" to.
        self._declined_paths: Set[Path] = set()

        # Load persisted paths
        self._load_persisted_paths()

        if self._env_scope is not None:
            self.allowed_paths = set(
                _intersect_scopes(self.allowed_paths, self._env_scope)
            )
            logger.info(
                "%s confines file access to %s",
                ALLOWED_PATHS_ENV,
                sorted(str(p) for p in self.allowed_paths),
            )

    @property
    def env_scope(self) -> Optional[List[Path]]:
        """The ``GAIA_ALLOWED_PATHS`` entries, or None when it is unset."""
        return self._env_scope

    def in_env_scope(self, path: Any) -> bool:
        """Whether *path* is inside ``GAIA_ALLOWED_PATHS`` or the scratch dir.

        Always True when the variable is unset.

        Args:
            path: Any path; ``~``, ``..`` and symlinks are resolved first.

        Returns:
            True when the narrowing setting does not exclude *path*.
        """
        if self._env_scope is None:
            return True
        real_path = Path(_real_path(path))
        if self.scratch_dir is not None and _path_is_within(
            real_path, self.scratch_dir
        ):
            return True
        return any(_path_is_within(real_path, limit) for limit in self._env_scope)

    def confine_roots(self, roots: Any) -> List[Path]:
        """Search roots cut down to ``GAIA_ALLOWED_PATHS``.

        For tools that walk folders wider than the allowlist on purpose (name
        searches over Documents, Downloads, ...). Unchanged when unset.

        Args:
            roots: Folders a tool is about to walk.

        Returns:
            The roots, each replaced by the part of it the setting allows.
        """
        if self._env_scope is None:
            return [Path(r) for r in roots]
        return _intersect_scopes(roots, self._env_scope, warn=False)

    def _setup_audit_logging(self):
        """Configure audit logging to file for write operations."""
        ensure_audit_log_handler(self.cache_dir)

    def _load_persisted_paths(self):
        """Load allowed paths from cache file, unless this scope was host-supplied."""
        if not self._use_persisted_grants:
            logger.debug(
                "Skipping machine-global grants in %s: this validator was built "
                "with an explicit allowlist.",
                self.config_file,
            )
            return
        from gaia.utils.file_lock import file_lock

        if self.config_file.exists():
            try:
                # Windows refuses an open while another process swaps the file in.
                with (
                    file_lock(self.config_file),
                    open(self.config_file, "r", encoding="utf-8") as f,
                ):
                    data = json.load(f)
                    for p in data.get("paths", []):
                        try:
                            path_obj = Path(p).resolve()
                            blocked, reason = self.is_read_blocked(str(path_obj))
                            if not blocked:
                                blocked, reason = self.is_write_blocked(str(path_obj))
                            if blocked:
                                logger.warning(
                                    "Ignoring saved grant %s from %s: %s",
                                    path_obj,
                                    self.config_file,
                                    reason,
                                )
                            elif path_obj.exists():
                                self.allowed_paths.add(path_obj)
                        except Exception as e:
                            logger.warning(f"Invalid path in cache {p}: {e}")
            except Exception as e:
                logger.error(
                    f"Failed to load allowed paths from {self.config_file}: {e}"
                )

    def _save_persisted_path(self, path: Path):
        """Save a new allowed path to cache file.

        A validator built from a host-supplied allowlist never writes here: its
        scope is one session's, and promoting it to the machine-global file
        would leak that session's access into every later one.
        """
        if not self._use_persisted_grants:
            logger.info(
                "Granting %s for this session only — a host-supplied allowlist "
                "is not promoted to the machine-global grants in %s.",
                path,
                self.config_file,
            )
            return
        from gaia.utils.file_lock import file_lock, write_text_atomic

        try:
            # Every GAIA process under this home shares the file.
            with file_lock(self.config_file):
                data = {"paths": []}
                if self.config_file.exists():
                    try:
                        with open(self.config_file, "r", encoding="utf-8") as f:
                            data = json.load(f)
                    except (OSError, json.JSONDecodeError) as load_err:
                        # Corrupt or unreadable cache file — start fresh and log
                        # so the situation is visible in debug output (CLAUDE.md
                        # prohibits bare except/pass).
                        logger.warning(
                            "Allowed-paths cache %s unreadable (%s); rebuilding.",
                            self.config_file,
                            load_err,
                        )

                str_path = str(path)
                if str_path not in data["paths"]:
                    data["paths"].append(str_path)
                    write_text_atomic(self.config_file, json.dumps(data, indent=2))
                    logger.info(f"Persisted new allowed path: {path}")
        except Exception as e:
            logger.error(f"Failed to save allowed path to {self.config_file}: {e}")

    @contextmanager
    def _prompt_guard(self):
        """Pause external progress indicators while prompting the user.

        Calls the ``on_prompt_start`` / ``on_prompt_end`` callbacks supplied
        at construction time so that a spinner running on a background thread
        does not race with ``input()`` on stdout (see #1089).
        """
        if self._on_prompt_start:
            try:
                self._on_prompt_start()
            except Exception as e:  # pragma: no cover – best-effort
                logger.debug("on_prompt_start callback failed: %s", e)
        try:
            yield
        finally:
            if self._on_prompt_end:
                try:
                    self._on_prompt_end()
                except Exception as e:  # pragma: no cover – best-effort
                    logger.debug("on_prompt_end callback failed: %s", e)

    def add_allowed_path(self, path: str) -> None:
        """
        Add a path to the allowed paths set.

        Under ``GAIA_ALLOWED_PATHS`` only the part of *path* inside it is added.

        Args:
            path: Path to add to allowed paths
        """
        if self._env_scope is not None:
            kept = _intersect_scopes([path], self._env_scope, warn=False)
            if not kept:
                logger.warning(
                    "Not granting %s: it is outside %s", path, ALLOWED_PATHS_ENV
                )
            self.allowed_paths.update(kept)
            return
        self.allowed_paths.add(Path(path).resolve())
        logger.debug(f"Added allowed path: {path}")

    def remove_allowed_path(self, path: str) -> None:
        """Withdraw a grant made by :meth:`add_allowed_path` for exactly *path*.

        A wider folder that holds *path* stays granted; use
        :meth:`withhold_path` to refuse *path* despite one.

        Args:
            path: The path that was granted.
        """
        self.allowed_paths.discard(Path(path).resolve())
        logger.debug("Removed allowed path: %s", path)

    def add_read_only_path(self, path: str) -> None:
        """Let reads under *path* through without widening the write scope.

        ``validate_read`` accepts anything inside *path* (secret files are
        still refused); ``is_path_allowed`` and every write check ignore it.

        Args:
            path: A directory or file to make readable.

        Raises:
            ValueError: *path* resolves to a drive root or covers the home folder.
        """
        real = Path(_real_path(path))
        if real == Path(real.anchor) or _path_is_within(Path.home().resolve(), real):
            raise ValueError(
                f"Refusing read-only access to '{path}' (resolves to '{real}'): it "
                "covers the drive or home folder. Grant a narrower folder."
            )
        self.read_only_paths.add(real)
        logger.debug("Added read-only path: %s", path)

    def remove_read_only_path(self, path: str) -> None:
        """Withdraw a grant made by :meth:`add_read_only_path`.

        Args:
            path: The path that was granted.
        """
        self.read_only_paths.discard(Path(_real_path(path)))

    def add_runnable_path(self, path: str) -> None:
        """Let scripts under *path* be run, and read, without widening writes.

        Args:
            path: The folder holding the scripts.

        Raises:
            ValueError: *path* resolves to a drive root or covers the home folder.
        """
        self.add_read_only_path(path)
        self.runnable_paths.add(Path(_real_path(path)))
        logger.debug("Added runnable path: %s", path)

    def remove_runnable_path(self, path: str) -> None:
        """Withdraw a grant made by :meth:`add_runnable_path`, its read included."""
        real = Path(_real_path(path))
        if real in self.runnable_paths:
            self.runnable_paths.discard(real)
            self.read_only_paths.discard(real)

    def is_runnable(self, path: str) -> bool:
        """Whether *path* is a script under a :meth:`add_runnable_path` grant.

        ``..`` and links are resolved first; a withheld or secret file is not.
        """
        try:
            real = Path(_real_path(path))
        except UncheckablePathError:
            return False
        if not any(_path_is_within(real, root) for root in self.runnable_paths):
            return False
        return self.validate_read(path, prompt_user=False)[0]

    def withhold_path(self, path: str, *, document: Optional[bool] = None) -> None:
        """Refuse everything under *path* until :meth:`release_path`.

        Wins over every grant, including a wider allowed folder, a read-only
        grant and full access, and is never offered as an approval prompt.

        Args:
            path: The folder (or file) the user removed.
            document: Whether *path* is a document taken off the chat, which
                changes the advice in the refusal. Unset, a path that is a
                file now counts as one; pass it when the file may be gone.
        """
        real = Path(_real_path(path))
        self.withheld_paths.add(real)
        if document if document is not None else real.is_file():
            self._withheld_files.add(real)
        self.allowed_paths = {
            p
            for p in self.allowed_paths
            if not _path_is_within(Path(_scope_root(p)), real)
        }
        logger.info("Withheld path: %s", real)

    def release_path(self, path: str) -> None:
        """Undo :meth:`withhold_path` for *path*.

        Args:
            path: The folder (or file) that was withheld.
        """
        real = Path(_real_path(path))
        self.withheld_paths.discard(real)
        self._withheld_files.discard(real)

    def is_withheld_document(self, path: Any) -> bool:
        """Whether *path* was withheld as a document rather than a folder."""
        return Path(_real_path(path)) in self._withheld_files

    def withheld_root(self, path: str) -> Optional[Path]:
        """The withheld folder *path* is in, or None."""
        real = Path(_real_path(path))
        for root in self.withheld_paths:
            if _path_is_within(real, root):
                return root
        return None

    @staticmethod
    def chat_data_root_of(path: Any) -> Optional[Path]:
        """GAIA's chat data folder when *path* is inside it, else None.

        It holds every chat's database, message attachments and document
        copies. Only a grant of the exact file, an attached one, opens
        anything there, and only to read: a folder, a read-only grant, an
        approval or full access never does, so one chat cannot read what was
        attached to another.

        Args:
            path: Any path; ``~``, ``..`` and symlinks are resolved first.
        """
        return _chat_data_root(Path(_real_path(path)))

    def _granted_exactly(self, real_path: Path) -> bool:
        """Whether *real_path* itself, not a folder holding it, was granted."""
        return any(
            _path_is_within(real_path, granted) and _path_is_within(granted, real_path)
            for granted in (
                Path(_scope_root(p)) for p in self._grants_nearest_first(real_path)
            )
        )

    def _grants_nearest_first(self, real_path: Path) -> Iterator[Path]:
        """Every grant, those naming *real_path* or a folder holding it first.

        Grants are stored resolved, so the matching one is usually found by
        spelling and a check need not canonicalise hundreds of file grants.
        A miss still tries every grant.
        """
        grants = set(self.allowed_paths)
        nearest = [p for p in (real_path, *real_path.parents) if p in grants]
        yield from nearest
        yield from (p for p in grants if p not in nearest)

    def _in_read_only_scope(self, path: str) -> bool:
        """Whether *path*, symlinks and ``..`` resolved, is under a read-only grant."""
        real = Path(_real_path(path))
        if self.chat_data_root_of(real) is not None:
            return False
        if any(_path_is_within(real, root) for root in self.read_only_paths):
            return True
        return self.is_generated_image(path)

    def is_generated_image(self, path: str) -> bool:
        """Whether *path* is an image GAIA's image tool saved, so reads may reach it.

        GAIA's state folder stays write-blocked; this opens reads of one kind
        of file in one folder. *path* must resolve (``..``, links and 8.3
        names followed) to a regular, singly linked file with an image suffix
        directly inside :func:`gaia.config.generated_images_dir`, and that
        folder must not itself be a link out of GAIA's state folder.

        Args:
            path: The path a tool was given.

        Returns:
            True only when every condition holds; False on any doubt.
        """
        import gaia.config as _config

        try:
            real = Path(_real_path(path))
            if real.suffix.lower() not in GENERATED_IMAGE_SUFFIXES:
                return False
            base = Path(_real_path(Path(_config.GAIA_CONFIG_DIR).absolute()))
            folder = base.joinpath(*_config.GENERATED_IMAGES_SUBDIR.parts)
            # cache/sd/images re-pointed by a link is no longer GAIA's folder.
            if os.path.normcase(_real_path(folder)) != os.path.normcase(str(folder)):
                return False
            if os.path.normcase(str(real.parent)) != os.path.normcase(str(folder)):
                return False
            info = os.lstat(real)
            # A hard link could name a file that lives elsewhere.
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return False
        except (OSError, ValueError) as exc:
            logger.debug("Not a generated image %s: %s", path, exc)
            return False
        if not self.in_env_scope(real) or self.withheld_root(str(real)) is not None:
            return False
        return not self.is_read_blocked(str(real))[0]

    def set_access_prompt(
        self,
        prompt: Optional[Callable[[Path], bool]],
        declines: Optional[Callable[[Path], bool]] = None,
    ) -> None:
        """Ask through *prompt* instead of stdin when a path is out of scope.

        Hosts whose user is not on this process's stdin (Agent UI, TUI) pass a
        callable that shows their own confirmation dialog. It receives the
        resolved path and returns True only when the user approved. Approval
        adds that exact path — the folder, or the single file — to this
        validator's in-memory scope; it is never persisted. Protected, temp,
        secret and whole-drive/home paths are refused without asking.

        Args:
            prompt: The callable, or None to restore the stdin prompt.
            declines: Optional check, without asking anyone, that *prompt*
                would refuse a path; refusal messages never suggest such a path.
        """
        self._access_prompt = prompt
        self._access_declines = declines if prompt is not None else None

    def note_access_answer(self, path: Path, declined: bool) -> None:
        """Record whether the user said no to *path*'s access prompt.

        A timed-out prompt is not a no, so it clears an earlier one too.
        """
        resolved = Path(_real_path(str(path))).resolve()
        if declined:
            self._declined_paths.add(resolved)
        else:
            self._declined_paths.discard(resolved)

    def _declined_by_user(self, path: str) -> bool:
        target = Path(_real_path(path)).resolve()
        return any(
            target == declined or declined in target.parents
            for declined in self._declined_paths
        )

    def _unaskable_reason(self, path: Path) -> str:
        """Why *path* stays refused whatever the user answers, or "".

        Args:
            path: A symlink-resolved path outside the allowlist.

        Returns:
            A reason when no approval may grant *path*, else "".
        """
        if not self.in_env_scope(path):
            return (
                f"'{path}' is outside {ALLOWED_PATHS_ENV}, which confines this "
                f"session to {sorted(str(p) for p in self._env_scope)}"
            )
        withheld = self.withheld_root(str(path))
        if withheld is not None:
            if withheld in self._withheld_files:
                return f"'{path}' was taken off this chat by the user"
            return f"'{path}' is in {withheld}, which the user removed from this chat"
        if self.chat_data_root_of(path) is not None:
            return (
                f"'{path}' is in GAIA's chat data, where a chat opens only what "
                "is attached to it"
            )
        read_blocked, reason = self.is_read_blocked(str(path))
        if read_blocked:
            return reason
        # Said as what the path is: this refuses reads as well as writes.
        protected = self._write_block(str(path))[0]
        if protected:
            return protected
        for root in _system_temp_roots():
            if _path_is_within(path, Path(os.path.realpath(root))):
                return f"'{path}' is inside the system temp directory '{root}'"
        # One click must not hand over a whole drive or the home tree.
        if path == Path(path.anchor) or _path_is_within(Path.home().resolve(), path):
            return f"'{path}' is too broad a grant: it covers the drive or home folder"
        # Nor a folder that holds somewhere no answer may grant.
        refused_roots = [
            *(os.path.realpath(root) for root in _system_temp_roots()),
            *BLOCKED_DIRECTORIES,
            *SECRET_DIRECTORIES,
        ]
        for root in refused_roots:
            if _path_is_within(Path(root), path):
                return f"'{path}' is too broad a grant: it contains '{root}'"
        return ""

    def grant_refusal_reason(self, path: str) -> str:
        """Why no approval may grant *path*, or "" when asking could grant it.

        Args:
            path: The path a caller is about to ask the user about.

        Returns:
            The reason *path* stays refused whatever the user answers, else "".
        """
        try:
            return self._unaskable_reason(Path(_real_path(path)))
        except UncheckablePathError as e:
            return str(e)

    def _can_prompt(self) -> bool:
        """True when a blocking ``input()`` would actually reach the requester."""
        if not _is_interactive():
            return False
        if self._interactive_check is None:
            return True
        return bool(self._interactive_check())

    def set_scratch_dir(self, path: str, must_exist: bool = True) -> None:
        """Grant the agent's own scratch directory, and only that directory.

        The system temp dir stays out of scope; denials for paths inside it
        name this directory instead (see :meth:`scratch_hint`).

        Args:
            path: An existing directory the agent owns for throwaway files.
            must_exist: False for one from :func:`acquire_scratch_dir`: another
                GAIA process can delete it at any time, and
                :func:`ensure_scratch_dir` makes it again before each use.

        Raises:
            NotADirectoryError: If *path* is not a directory, or is missing
                when it must exist.
        """
        resolved = Path(path).resolve()
        # A peer can recreate a missing directory between is_dir() and exists().
        # Decide from one observation so a fresh directory is never mistaken for a file.
        try:
            valid = stat.S_ISDIR(resolved.stat().st_mode)
        except FileNotFoundError:
            valid = not must_exist
        if not valid:
            raise NotADirectoryError(
                f"Scratch directory '{resolved}' does not exist. Create it "
                f"(e.g. tempfile.mkdtemp()) before handing it to PathValidator."
            )
        self.scratch_dir = resolved
        self.allowed_paths.add(resolved)
        logger.debug("Scratch directory granted: %s", resolved)

    def scratch_hint(self, path: str) -> str:
        """Suffix for a denial of *path* that points at the scratch directory.

        Args:
            path: The path that was refused.

        Returns:
            A sentence naming the scratch directory when *path* is inside a
            system temp directory and a scratch directory is set, else "".
        """
        if self.scratch_dir is None:
            return ""
        real_path = Path(_real_path(path))
        for root in _system_temp_roots():
            if _path_is_within(real_path, Path(os.path.realpath(root))):
                return (
                    f" The system temp directory is off-limits; put temporary "
                    f"files in your scratch directory instead: {self.scratch_dir}"
                )
        return ""

    def _folders_inside_home_hint(self, path: Path) -> str:
        """Folders to ask for instead when *path* holds the whole home folder.

        Args:
            path: A symlink-resolved path refused as too broad.

        Returns:
            A sentence naming the user folders an approval could grant, or ""
            when *path* does not hold the home folder or nobody can approve.
            A folder the host would refuse without asking is never named.
        """
        home = Path.home().resolve()
        if not _path_is_within(home, path):
            return ""
        if self._access_prompt is None and not self._can_prompt():
            return ""
        declines = self._access_declines
        askable = []
        for name in _USER_FOLDER_NAMES:
            folder = home / name
            if not folder.is_dir():
                continue
            real = Path(_real_path(folder))
            if self._unaskable_reason(real) or (declines and declines(real)):
                continue
            askable.append(f"'{folder}'")
        if not askable:
            return ""
        return (
            " A folder inside the home folder can still be approved: use the "
            f"specific folder you need instead, such as {', '.join(askable)}."
        )

    def access_denied_message(self, path: str) -> str:
        """The error for an out-of-scope *path*, with a remedy this host offers.

        Args:
            path: The path that was refused.

        Returns:
            ``Access denied: '<path>' is not in allowed paths.`` followed by what
            the user can actually do about it here.
        """
        try:
            real_path = Path(_real_path(path))
        except UncheckablePathError as e:
            return f"Access denied: {e}"
        withheld = self.withheld_root(path)
        if withheld is not None and withheld in self._withheld_files:
            return (
                f"Access denied: the user took '{withheld.name}' off this chat. "
                "Don't try another way to reach it; tell the user to attach it "
                "to this chat again if they want it used."
            )
        if withheld is not None:
            return (
                f"Access denied: '{path}' is in {withheld}, which the user removed "
                "from this chat's folders. Don't try another way to reach it; tell "
                "the user it can be added back under Environment in the session "
                "panel."
            )
        if self.chat_data_root_of(real_path) is not None:
            return (
                f"Access denied: '{real_path.name}' is not attached to this chat. "
                "Don't try another way to reach it; tell the user to attach it to "
                "this chat if they want it used."
            )
        if self._declined_by_user(path):
            return (
                f"Access denied: the user declined access to '{path}' when asked. "
                "The file is fine; GAIA may not read it. Don't reach it, or what "
                "it holds, another way. Tell the user, and offer to read it if "
                "they attach it to this chat or allow it when asked again."
            )
        message = f"Access denied: '{path}' is not in allowed paths."
        unaskable = self._unaskable_reason(real_path)
        if unaskable:
            remedy = (
                f" No approval can grant it: {unaskable.rstrip('.')}."
                f"{_ADMIN_ONLY if _is_os_file(real_path) else ''}"
                f"{self._folders_inside_home_hint(real_path)}"
            )
        elif self._access_prompt is not None or self._can_prompt():
            remedy = (
                " To use it, ask again and approve access when prompted, or "
                "attach the file to this chat."
                f"{_NO_WORKAROUND}"
            )
        else:
            remedy = (
                " Attach the file to this session, or start the agent with an "
                "allowed_paths list that covers it."
                f"{_NO_WORKAROUND}"
            )
        return f"{message}{remedy}{self.scratch_hint(path)}"

    def is_path_allowed(self, path: str, prompt_user: bool = True) -> bool:
        """
        Check if a path is allowed. If not, optionally prompt the user.

        Args:
            path: Path to check
            prompt_user: Whether to ask user for permission if path is not allowed

        Returns:
            True if allowed, False otherwise
        """
        try:
            # Resolve path using os.path.realpath to follow symlinks
            # This prevents TOCTOU attacks by resolving at check time
            real_path = Path(_real_path(path))
            real_path_str = str(real_path)

            # Held to the env scope even if something added a wider grant directly.
            if not self.in_env_scope(real_path):
                return False
            if self.withheld_root(real_path_str) is not None:
                return False
            if _chat_data_root(real_path) is not None:
                return self._granted_exactly(real_path)

            # macOS /var symlink handling: normalize by removing /private prefix.
            # Use the module-level helper so is_write_blocked applies the same
            # rule (otherwise /etc/<file> slips past the blocklist on Darwin).
            norm_real_path = _normalize_macos_symlinks(real_path_str)

            # Check if real path is within any allowed directory
            for allowed_path in self._grants_nearest_first(real_path):
                try:
                    # Ensure allowed_path is also resolved to handle symlinks correctly
                    # IMPORTANT: Use str(allowed_path) as allowed_path might already be a Path object
                    res_allowed = Path(_scope_root(allowed_path))
                    allowed_path_str = str(res_allowed)
                    norm_allowed_path = _normalize_macos_symlinks(allowed_path_str)

                    # Robust check using string prefix on normalized paths.
                    # Append os.sep to prevent prefix attacks where
                    # /home/user/project matches /home/user/project-secrets
                    norm_allowed_with_sep = (
                        norm_allowed_path
                        if norm_allowed_path.endswith(os.sep)
                        else norm_allowed_path + os.sep
                    )
                    if (
                        norm_real_path == norm_allowed_path
                        or norm_real_path.startswith(norm_allowed_with_sep)
                    ):
                        return True

                    # Fallback to relative_to for safety
                    real_path.relative_to(res_allowed)
                    return True
                except (ValueError, RuntimeError):
                    continue

            # If we get here, path is not allowed. Prompt user?
            if prompt_user:
                return self._prompt_user_for_access(real_path)

            return False

        except Exception as e:
            logger.error(f"Error validating path {path}: {e}")
            return False

    def _prompt_user_for_access(self, path: Path) -> bool:
        """Prompt user to allow access to a path.

        In non-interactive environments (Agent UI, API server, CI) ``input()``
        would block the thread indefinitely. Detect that and auto-deny so the
        agent surfaces a clean "access denied" error instead of hanging.
        Interactive CLI usage (TTY) still prompts normally. A host-supplied
        prompt (:meth:`set_access_prompt`) replaces both.
        """
        if self._access_prompt is not None:
            return self._ask_host_for_access(path)

        reason = self._unaskable_reason(path)
        if reason:
            logger.warning("Path %s outside allowlist; not asking: %s", path, reason)
            return False

        if not self._can_prompt():
            logger.warning(
                "Path %s outside allowlist; auto-denying (no interactive "
                "requester on this process's stdin). Configure allowed_paths "
                "to grant access.",
                path,
            )
            return False

        with self._prompt_guard():
            print(
                "\n⚠️  SECURITY WARNING: Agent is attempting to access a path outside allowed directories."
            )
            print(f"   Path: {path}")
            print(f"   Allowed: {[str(p) for p in self.allowed_paths]}")

            while True:
                response = (
                    input("Allow this access? [y]es / [n]o / [a]lways: ")
                    .lower()
                    .strip()
                )

                if response in ["y", "yes"]:
                    # Allow for this session only (add to memory but don't persist)
                    # We add the specific file or directory to allowed paths
                    self.allowed_paths.add(path)
                    logger.info(f"User temporarily allowed access to: {path}")
                    return True

                elif response in ["a", "always"]:
                    # Allow and persist
                    self.allowed_paths.add(path)
                    self._save_persisted_path(path)
                    logger.info(f"User permanently allowed access to: {path}")
                    return True

                elif response in ["n", "no"]:
                    logger.warning(f"User denied access to: {path}")
                    return False

                print("Please answer 'y', 'n', or 'a'.")

    def _ask_host_for_access(self, path: Path) -> bool:
        """Grant *path* for this session if the host's prompt approves it."""
        reason = self._unaskable_reason(path)
        if reason:
            logger.warning("Path %s outside allowlist; not asking: %s", path, reason)
            return False
        if self._access_prompt(path) is not True:
            logger.warning("User denied access to: %s", path)
            return False
        self.allowed_paths.add(path)
        logger.info("User allowed access to %s for this session", path)
        return True

    # ── Read Guardrails ───────────────────────────────────────────────

    def is_read_blocked(self, path: str) -> Tuple[bool, str]:
        """Check whether a path holds secrets the agent must not read back.

        Args:
            path: File path to check for read permission.

        Returns:
            Tuple of (is_blocked, reason). If blocked, reason explains why.
        """
        return read_block(path)

    def _missing_instead_of_prompt(self, path: str) -> str:
        """A "not found" refusal for an out-of-scope *path* that is not there.

        Only for a path the user would otherwise be asked about: asking to
        approve a file that does not exist is a wait with nothing behind it.
        A path no answer may grant keeps its usual refusal, missing or not, so
        protected and secret locations reveal nothing new. Where nobody can be
        asked, the plain "access denied" is kept for the same reason.

        Args:
            path: A path outside the allowlist.

        Returns:
            The refusal, or "" when the path exists, cannot be checked, or
            would not be offered for approval.
        """
        if self._access_prompt is None and not self._can_prompt():
            return ""
        try:
            real_path = Path(_real_path(path))
        except UncheckablePathError:
            return ""
        if self._unaskable_reason(real_path):
            return ""
        try:
            real_path.stat()
            return ""
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError:
            # Unreadable is not missing; let the user decide as before.
            return ""
        message = (
            f"{MISSING_REFUSAL_PREFIX}'{path}' does not exist, so access was not "
            "requested. "
            "Check the name and folder, or ask the user where the file is."
        )
        candidates = self._in_scope_files_named(real_path.name)
        if candidates:
            listed = ", ".join(f"'{c}'" for c in candidates)
            message += f" A file with that name is available here: {listed}."
        return message

    def _in_scope_files_named(self, name: str) -> List[str]:
        """Readable files already in scope called *name*: grants and their children.

        Args:
            name: The file name to look for (compared case-insensitively).

        Returns:
            Sorted paths; one stat per grant, never a directory walk.
        """
        wanted = name.lower()
        found = set()
        for root in [*self.allowed_paths, *self.read_only_paths]:
            for candidate in (root, root / name):
                if candidate.name.lower() != wanted:
                    continue
                if not candidate.is_file():
                    continue
                if self.is_read_blocked(str(candidate))[0]:
                    continue
                found.add(str(candidate))
        return sorted(found)

    def validate_read(self, path: str, prompt_user: bool = True) -> Tuple[bool, str]:
        """Allowlist + sensitive-file check for a read.

        An out-of-scope path that does not exist is refused as not found
        rather than offered for approval (see :meth:`_missing_instead_of_prompt`).

        Args:
            path: File path to validate for reading.
            prompt_user: Whether to prompt the user when the path is out of scope.

        Returns:
            Tuple of (is_allowed, reason). If not allowed, reason explains why.
        """
        try:
            _real_path(path)
        except UncheckablePathError as e:
            return (False, f"Access denied: {e}")
        if self.withheld_root(path) is not None:
            return (False, self.access_denied_message(path))
        if not self._in_read_only_scope(path) and not self.is_path_allowed(
            path, prompt_user=False
        ):
            missing = self._missing_instead_of_prompt(path) if prompt_user else ""
            if missing:
                return (False, missing)
            if not prompt_user or not self.is_path_allowed(path, prompt_user=True):
                return (False, self.access_denied_message(path))

        is_blocked, reason = self.is_read_blocked(path)
        if is_blocked:
            return (False, reason)

        return (True, "")

    # ── Write Guardrails ──────────────────────────────────────────────

    def is_write_blocked(self, path: str) -> Tuple[bool, str]:
        """Check if a path is blocked for write operations.

        Checks against:
        1. System/blocked directories (Windows, /etc, .ssh, ~/.gaia, etc.)
           and credential folders (~/.aws, ~/.kube, ~/.docker, gcloud, ...)
        2. Sensitive file names (.env, credentials, keys, etc.)
        3. Sensitive file extensions (.pem, .key, .crt, etc.)
        4. Files that execute on their own (shell rc, PowerShell profile,
           autostart entries, git hooks and config)

        Args:
            path: File path to check for write permission.

        Returns:
            Tuple of (is_blocked, reason). If blocked, reason explains why.
        """
        why, advice = self._write_block(path)
        if not why:
            return (False, "")
        return (True, f"Write blocked: {why}{advice}")

    def _write_block(self, path: str) -> Tuple[str, str]:
        """Why *path* may not be written, and what to say to a writer.

        Returns:
            ``(why, advice)``: *why* names what the path is, with no verb, so
            a refused read can give it too; *advice* is for a writer only.
            ``("", "")`` when the path may be written.
        """
        try:
            # Use os.path.realpath exclusively for symlink resolution — do NOT
            # chain Path.resolve(), which re-resolves on Python <3.12 via a
            # separate code path and can disagree with realpath.
            real_path_str = _real_path(path)
            real_path = Path(real_path_str)
            # Apply macOS /private normalization so /etc, /var/run, etc. match
            # the BLOCKED_DIRECTORIES entries (they're stored unprefixed).
            norm_path = os.path.normpath(_normalize_macos_symlinks(real_path_str))
            file_name = real_path.name.lower()
            file_ext = real_path.suffix.lower()

            # Chats share one copy of each attached file; editing it edits theirs.
            if _chat_data_root(real_path) is not None:
                return (
                    f"'{real_path.name}' is GAIA's copy of a file "
                    "attached to a chat, which other chats may share",
                    ". Save the changed version as a new file in a folder this "
                    "chat can write to.",
                )

            # Check blocked directories (case-insensitive on Windows and macOS)
            fold = _case_insensitive_paths()
            for blocked_dir in BLOCKED_DIRECTORIES:
                normalized_blocked = os.path.normpath(
                    _normalize_macos_symlinks(blocked_dir)
                )
                cmp_norm = norm_path.lower() if fold else norm_path
                cmp_blocked = normalized_blocked.lower() if fold else normalized_blocked
                if cmp_norm.startswith(cmp_blocked + os.sep) or cmp_norm == cmp_blocked:
                    if _is_gaia_state_dir(normalized_blocked) and (
                        _is_gaia_user_content(norm_path, normalized_blocked)
                    ):
                        continue
                    return (
                        f"'{real_path}' is inside protected directory "
                        f"'{blocked_dir}'",
                        "",
                    )

            # Credential folders also hold config their tools execute.
            for secret_dir in SECRET_DIRECTORIES:
                if _path_is_within(real_path, Path(secret_dir)):
                    return (
                        f"'{real_path}' is inside protected directory "
                        f"'{secret_dir}', which holds credentials and tool "
                        "configuration",
                        ". Edit it yourself if you need to.",
                    )
            shared = secret_folder_sharing(real_path)
            if shared:
                return (
                    f"'{real_path}' is the same file as one inside "
                    f"'{shared}', which holds credentials and tool configuration",
                    ". Edit it yourself if you need to.",
                )

            # Check sensitive file names
            if file_name in {s.lower() for s in SENSITIVE_FILE_NAMES}:
                return (
                    f"'{real_path.name}' is a sensitive file "
                    "(credentials/keys/secrets)",
                    ". Writing to it is not allowed.",
                )

            # Check sensitive extensions
            if file_ext in SENSITIVE_EXTENSIONS:
                return (
                    f"files with extension '{file_ext}' are sensitive "
                    "(certificates/keys)",
                    ". Writing is not allowed.",
                )

            startup_reason = _startup_execution_reason(real_path)
            if startup_reason:
                return (
                    startup_reason,
                    ". Writing to it would make the agent's content run on your "
                    "machine without you asking. Edit it yourself if that is what "
                    "you intended.",
                )

            return ("", "")

        except UncheckablePathError as e:
            return (str(e), "")
        except Exception as e:
            logger.error(f"Error checking write block for {path}: {e}")
            # Fail-closed: block if we can't determine safety
            return (f"unable to validate path safety: {e}", "")

    def validate_write(
        self,
        path: str,
        content_size: int = 0,
        prompt_user: bool = True,
    ) -> Tuple[bool, str]:
        """Comprehensive write validation combining all guardrails.

        Checks in order:
        1. Path is in allowed paths (allowlist)
        2. Path is not in blocked directories (denylist)
        3. File is not a sensitive file
        4. Content size is within limits
        5. If file exists, prompts for overwrite confirmation

        Args:
            path: File path to validate for writing.
            content_size: Size of content to write in bytes (0 to skip check).
            prompt_user: Whether to prompt the user for confirmations.

        Returns:
            Tuple of (is_allowed, reason). If not allowed, reason explains why.
        """
        try:
            _real_path(path)
        except UncheckablePathError as e:
            return (False, f"Access denied: {e}")

        # 1. Check allowlist
        if not self.is_path_allowed(path, prompt_user=prompt_user):
            return (False, self.access_denied_message(path))

        # 2. Check blocked directories and sensitive files
        is_blocked, reason = self.is_write_blocked(path)
        if is_blocked:
            return (False, reason)

        # 3. Check content size
        if content_size > MAX_WRITE_SIZE_BYTES:
            size_mb = content_size / (1024 * 1024)
            limit_mb = MAX_WRITE_SIZE_BYTES / (1024 * 1024)
            return (
                False,
                f"Write blocked: content size ({size_mb:.1f} MB) exceeds "
                f"maximum allowed size ({limit_mb:.0f} MB)",
            )

        # 4. Overwrite confirmation for existing files
        real_path = Path(_real_path(path))
        if real_path.exists() and prompt_user:
            try:
                existing_size = real_path.stat().st_size
                if not self._prompt_overwrite(real_path, existing_size):
                    return (False, f"User declined to overwrite '{real_path}'")
            except OSError as exc:
                # TOCTOU: file may have been deleted or rotated between the
                # existence check and the stat/prompt. Explicitly log the
                # skip per CLAUDE.md's no-silent-fallback rule and treat it
                # as a new file (no prompt).
                logger.debug(
                    "validate_write: could not stat %s before overwrite "
                    "prompt (%s); treating as new file.",
                    real_path,
                    exc,
                )

        return (True, "")

    def _prompt_overwrite(self, path: Path, existing_size: int) -> bool:
        """Prompt user before overwriting an existing file.

        In non-interactive environments auto-approve the overwrite — the
        write already passed allowlist + blocklist + size checks, and a
        timestamped ``.bak`` backup is created separately in ``create_backup``,
        so data loss is recoverable. When no backup can be made,
        ``create_backup`` raises :class:`BackupError` and the write is refused.
        Blocking on ``input()`` in a server context would hang the request
        instead.

        Args:
            path: Path to the existing file.
            existing_size: Current file size in bytes.

        Returns:
            True if user approves overwrite (or non-interactive), False otherwise.
        """
        if not self._can_prompt():
            logger.info(
                "Auto-approving overwrite of %s (no interactive requester on "
                "this process's stdin, "
                "backup will be created)",
                path,
            )
            return True

        size_str = format_size(existing_size)
        with self._prompt_guard():
            print(f"\n⚠️  File already exists: {path} ({size_str})")

            while True:
                response = input("Overwrite this file? [y]es / [n]o: ").lower().strip()
                if response in ["y", "yes"]:
                    logger.info(f"User approved overwrite of: {path}")
                    return True
                elif response in ["n", "no"]:
                    logger.info(f"User declined overwrite of: {path}")
                    return False
                print("Please answer 'y' or 'n'.")

    def create_backup(self, path: str) -> Optional[str]:
        """Back up *path* under this validator's cache dir; see :func:`backup_file`.

        Raises:
            BackupError: *path* exists but could not be backed up.
        """
        return backup_file(path, self.cache_dir)

    def audit_write(
        self, operation: str, path: str, size: int, status: str, detail: str = ""
    ) -> None:
        """Log a file write operation to the audit log.

        Args:
            operation: Type of operation (write, edit, delete, etc.)
            path: File path that was modified.
            size: Size of content written in bytes.
            status: Result status (success, denied, error).
            detail: Additional detail about the operation.
        """
        size_str = format_size(size) if size > 0 else "N/A"
        msg = f"{operation.upper()} | {status} | {path} | {size_str}"
        if detail:
            msg += f" | {detail}"

        if status == "success":
            audit_logger.info(msg)
        elif status == "denied":
            audit_logger.warning(msg)
        else:
            audit_logger.error(msg)


def backup_file(path: str, cache_dir: Optional[Path] = None) -> Optional[str]:
    """Create a timestamped backup of a file before modification.

    Backups live under ``<cache_dir>/backups``, at the original's absolute
    path, so editing a repository never leaves files in it. The backups
    directory and everything below it is owner-only, and only the newest
    :data:`BACKUP_GENERATIONS` backups of each file are kept.

    Args:
        path: Path to the file to back up.
        cache_dir: GAIA's cache directory; defaults to ``~/.gaia/cache``.

    Returns:
        Backup file path, or None if the file doesn't exist.

    Raises:
        BackupError: The file exists but could not be copied. Callers must
            not modify it — the overwrite was approved on the promise of a
            backup.
    """
    real_path = Path(os.path.realpath(path)).resolve()
    if not real_path.exists():
        return None

    from gaia.config import gaia_home

    root = (cache_dir or (gaia_home() / "cache")) / "backups"
    stamp_time = datetime.datetime.now()
    # A drive or UNC share becomes one plain folder name under backups/.
    drive = re.sub(r"[:\\/]+", "_", real_path.drive).strip("_")
    parts = ([drive] if drive else []) + list(
        real_path.parent.relative_to(real_path.anchor).parts
    )
    mirror = root.joinpath(*parts)

    # ".bak" goes LAST. Keeping the original extension made a backup of
    # tests/test_x.py land as test_x.<stamp>.bak.py, which pytest
    # collects and cannot import, so editing a test file broke the whole
    # suite. Nothing globs *.bak.
    def _backup_at(moment: datetime.datetime) -> Path:
        return mirror / f"{real_path.name}.{moment:%Y%m%d_%H%M%S_%f}.bak"

    backup_path = _backup_at(stamp_time)

    try:
        root.parent.mkdir(parents=True, exist_ok=True)
        # One level at a time: mkdir(parents=True) ignores mode for parents.
        for depth in range(len(parts) + 1):
            root.joinpath(*parts[:depth]).mkdir(mode=0o700, exist_ok=True)
        # mkdir's mode does not narrow a directory that already exists.
        root.chmod(0o700)
        # Two edits on one clock tick must not share (and clobber) a backup.
        while backup_path.exists():
            stamp_time += datetime.timedelta(microseconds=1)
            backup_path = _backup_at(stamp_time)
        shutil.copy2(str(real_path), str(backup_path))
    except OSError as e:
        logger.error("Failed to back up %s to %s: %s", real_path, backup_path, e)
        # A copy that died mid-stream leaves a truncated .bak that still counts
        # as a generation, so it can evict a good backup from the rotation.
        with contextlib.suppress(OSError):
            backup_path.unlink(missing_ok=True)
        raise BackupError(
            f"Refused to modify {real_path}: backing it up to {backup_path} "
            f"failed ({e}). Nothing was written. Free disk space or make "
            f"{root} writable, then retry."
        ) from e
    audit_logger.info(f"BACKUP | {real_path} -> {backup_path}")
    logger.debug(f"Created backup: {backup_path}")

    # The optional microseconds keep pruning backups named before they existed.
    stamped = re.compile(re.escape(real_path.name) + r"\.\d{8}_\d{6}(_\d{6})?\.bak")
    try:
        # The timestamp format sorts chronologically by name.
        generations = sorted(p for p in mirror.iterdir() if stamped.fullmatch(p.name))
        for stale in generations[:-BACKUP_GENERATIONS]:
            stale.unlink()
    except OSError as e:
        logger.warning(
            "Failed to prune old backups of %s in %s: %s", real_path, mirror, e
        )
    return str(backup_path)


def _is_interactive() -> bool:
    """Return True when stdin is a TTY connected to a real terminal.

    Used to suppress blocking ``input()`` prompts when the validator runs
    inside the Agent UI server, API server, or any non-TTY context (CI, pipe).
    """
    return stdin_is_interactive()
