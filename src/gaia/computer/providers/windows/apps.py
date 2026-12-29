# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Apps on Windows: what is installed, what is running, launch and quit.

The installed list comes from the Start menu's own app list (the shell's
AppsFolder). If Windows returns only packaged apps, also check the shared
Start menu for registered shortcuts and argument-free system utilities.
The local index lives under
``<gaia home>/computer/apps.json`` and refreshes daily or on a name miss;
what is running is read live, once per question. The index is private data about
the user's PC: it stays on disk there and its contents are never logged.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Collection, Dict, Iterable, List, Optional, Sequence

from gaia.computer.errors import ComputerError, NotFound, NotSupported
from gaia.computer.gate import (
    GAIA_APPS,
    TIER_CLICK,
    TIER_CONFIRM,
    TIER_FULL,
    TIER_NEVER,
    TIER_VIEW,
    app_key,
    tier_of,
)
from gaia.computer.model import (
    ActionSpec,
    Level,
    PropertySpec,
    Provider,
    Resource,
    Risk,
    split_address,
)
from gaia.computer.providers.windows import app_launch, libreoffice
from gaia.computer.providers.windows._com import ComThread
from gaia.computer.providers.windows.app_names import APP_ALIASES
from gaia.computer.providers.windows.windows import add_hint
from gaia.home import gaia_home
from gaia.logger import get_logger

log = get_logger(__name__)

INDEX_VERSION = 3
#: Age after which the index is rebuilt in the background.
STALE_SECONDS = 24 * 3600
#: Coalesce spelling retries and the engine's per-word searches after a miss.
MISS_REFRESH_SECONDS = 5.0
INDEX_BUILD_TIMEOUT = 60.0
# Shell extensions can stall. Keep inventory off the UI Automation apartment,
# with a single lazy worker even after an operation outlives its timeout.
_INVENTORY = ComThread("gaia-start-menu", single_flight=True)
LAUNCH_TIMEOUT = 20.0
QUIT_TIMEOUT = 10.0
FORCE_QUIT_TIMEOUT = 5.0
#: After the process appears, how long to keep waiting for its window.
WINDOW_GRACE = 5.0
#: How long one process and window snapshot answers repeated questions.
SNAPSHOT_SECONDS = 0.5

#: Processes Windows needs; ending them signs the user out or crashes the PC.
_SYSTEM_CRITICAL = frozenset(
    {
        "csrss",
        "dwm",
        "fontdrvhost",
        "lsass",
        "services",
        "sihost",
        "smss",
        "svchost",
        "system",
        "wininit",
        "winlogon",
        "ctfmon",
        "registry",
    }
)

#: category -> (executable keys, words in the app's name)
_CATEGORIES: Dict[str, tuple] = {
    "browser": (
        {
            "chrome",
            "msedge",
            "firefox",
            "brave",
            "opera",
            "vivaldi",
            "arc",
            "iexplore",
        },
        ("browser", "chrome", "firefox", "edge"),
    ),
    "terminal": (
        {
            "windowsterminal",
            "wt",
            "cmd",
            "powershell",
            "pwsh",
            "conhost",
            "wsl",
            "bash",
            "alacritty",
            "wezterm-gui",
        },
        ("terminal", "command prompt", "powershell"),
    ),
    "editor": (
        {
            "code",
            "cursor",
            "devenv",
            "notepad",
            "notepad++",
            "sublime_text",
            "idea64",
            "pycharm64",
            "webstorm64",
            "clion64",
            "rider64",
            "zed",
        },
        ("notepad", "visual studio", "editor"),
    ),
    "chat": (
        {
            "teams",
            "ms-teams",
            "slack",
            "discord",
            "zoom",
            "telegram",
            "whatsapp",
            "signal",
            "skype",
        },
        ("teams", "slack", "discord", "zoom", "telegram", "whatsapp", "signal"),
    ),
    "office": (
        {
            "winword",
            "excel",
            "powerpnt",
            "outlook",
            "olk",
            "onenote",
            "msaccess",
            "mspub",
            "acrord32",
            "acrobat",
            "soffice",
        },
        ("word", "excel", "powerpoint", "outlook", "onenote", "acrobat", "office"),
    ),
    "media": (
        {
            "spotify",
            "vlc",
            "wmplayer",
            "microsoft.media.player",
            "photosapp",
            "microsoft.photos",
            "windowscamera",
            "clipchamp",
            "obs64",
        },
        ("player", "music", "photos", "video", "camera", "spotify", "media"),
    ),
    "graphics": (
        {"mspaint", "paintstudio.view", "photoshop", "gimp", "inkscape", "blender"},
        ("paint", "photoshop", "gimp", "draw"),
    ),
    "system": (
        {
            "systemsettings",
            "taskmgr",
            "control",
            "explorer",
            "mmc",
            "regedit",
            "msinfo32",
            "devmgmt",
            "perfmon",
            "resmon",
            "eventvwr",
        },
        (
            "settings",
            "control panel",
            "task manager",
            "file explorer",
            "device manager",
            "event viewer",
            "registry",
            "system information",
        ),
    ),
    "utility": (
        {
            "calculatorapp",
            "calc",
            "snippingtool",
            "charmap",
            "time",
            "magnify",
            "osk",
        },
        ("calculator", "snipping", "clock", "character map", "magnifier"),
    ),
}

_TOKEN = re.compile(r"[a-z0-9+]+")


# -- pure helpers (unit-tested on every OS) ----------------------------------


def slug(name: str) -> str:
    """A stable key from a display name: ``"Snipping Tool"`` -> ``"snipping-tool"``."""
    return re.sub(r"[^\w+.]+", "-", str(name or "").casefold()).strip("-.") or "app"


def category_of(exe: Optional[str], name: str) -> Optional[str]:
    """Browser, terminal, editor, chat, office, media, graphics, system or utility."""
    key = app_key(exe) if exe else ""
    for category, (exes, _) in _CATEGORIES.items():
        if key and key in exes:
            return category
    words = set(_TOKEN.findall(str(name or "").casefold()))
    text = " ".join(_TOKEN.findall(str(name or "").casefold()))
    for category, (_, phrases) in _CATEGORIES.items():
        for phrase in phrases:
            if (" " in phrase and phrase in text) or phrase in words:
                return category
    return None


def exe_from_target(app_id: str, target: Optional[str]) -> Optional[str]:
    """The executable key a non-packaged Start entry runs, when it names one."""
    if app_id == "Microsoft.Windows.Explorer":
        return "explorer"
    text = str(target or "").strip().strip('"')
    if text.casefold().endswith(".exe"):
        return app_key(text)
    return None


def exe_from_manifest(manifest_xml: str, app_id: str) -> Optional[str]:
    """The executable of application *app_id* in a package's ``AppxManifest.xml``."""
    try:
        root = ET.fromstring(manifest_xml)
    except ET.ParseError as e:
        raise ValueError(f"unreadable AppxManifest.xml: {e}") from e
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] != "Application":
            continue
        if el.get("Id") != app_id:
            continue
        exe = el.get("Executable") or ""
        if not exe or "$" in exe:
            return None
        return app_key(exe)
    return None


def assign_keys(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Give every index row a unique key.

    An app's key is its executable's key when known, so it matches the running
    process and the per-app grant. When several Start entries run the same
    executable, the one whose name best matches gets the executable key and
    the others are keyed by name.
    """

    def rank(row: Dict[str, Any]) -> tuple:
        exe = row.get("exe") or ""
        return (
            not exe,
            exe not in slug(row["name"]).replace("-", ""),
            len(row["name"]),
        )

    taken: set = set()
    out = []
    for row in sorted(rows, key=rank):
        base = row.get("exe") or slug(row["name"])
        key = base if base not in taken else slug(row["name"])
        n = 2
        stem = key
        while key in taken:
            key = f"{stem}-{n}"
            n += 1
        taken.add(key)
        out.append(dict(row, key=key))
    return sorted(out, key=lambda r: r["name"].casefold())


def is_stale(built: float, now: float, max_age: float = STALE_SECONDS) -> bool:
    return not built or now - built > max_age or built > now + 300


@dataclass
class AppEntry:
    key: str
    name: str
    #: The Start menu's launch id (an AppUserModelID or a path), when installed.
    launch_id: Optional[str]
    exe: Optional[str]
    category: Optional[str]
    running: bool = False
    windows: int = 0

    @property
    def is_open(self) -> bool:
        """A shared host can expose the app's window under another process name."""
        return self.running or self.windows > 0


def merge(
    index: Sequence[Dict[str, Any]],
    running: Collection[str],
    window_counts: Dict[str, int],
) -> Dict[str, AppEntry]:
    """Installed apps plus what runs now.

    Args:
        index: Rows of the on-disk index.
        running: Executable keys of the processes running now.
        window_counts: App key -> number of its top-level windows.
    """
    out: Dict[str, AppEntry] = {}
    covered = set()
    for row in index:
        exe = row.get("exe")
        out[row["key"]] = AppEntry(
            key=row["key"],
            name=row["name"],
            launch_id=row.get("id"),
            exe=exe,
            category=row.get("category"),
            running=bool(exe and exe in running),
            windows=window_counts.get(exe, 0) if exe else 0,
        )
        if exe:
            covered.add(exe)
    for exe, count in window_counts.items():
        if exe in covered or not count:
            continue
        key = exe if exe not in out else f"{exe}-running"
        out[key] = AppEntry(
            key=key,
            name=exe,
            launch_id=None,
            exe=exe,
            category=category_of(exe, exe),
            running=exe in running,
            windows=count,
        )
    return out


def rank_matches(entries: Iterable[AppEntry], query: str) -> List[AppEntry]:
    """Match search words or a complete window alias, with open apps first."""
    words = str(query or "").casefold().replace("_", " ").split()
    running = words[:1] == ["running"]
    aliases = APP_ALIASES.get(" ".join(words[1:] if running else words), ())
    hits = []
    for e in entries:
        hay = " ".join(
            str(t)
            for t in (
                e.name,
                e.key,
                e.exe or "",
                e.category or "",
                "running" if e.is_open else "",
            )
        ).casefold()
        # The menu key can differ from the owning process. Include direct
        # matches too: an alias is a search term, never a launch decision.
        alias = (e.exe or "").casefold() in aliases
        if all(w in hay for w in words) or (alias and (not running or e.is_open)):
            hits.append(e)
    return sorted(hits, key=lambda e: (not e.is_open, e.name.casefold()))


# -- the index -----------------------------------------------------------------


def index_path() -> Path:
    return gaia_home() / "computer" / "apps.json"


def _system_directory() -> Path:
    """Resolve the native Windows directory without trusting profile variables."""
    import ctypes

    buf = ctypes.create_unicode_buffer(32768)
    if not 0 < ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)) < len(buf):
        raise ComputerError("Windows could not identify its system directory.")
    return Path(buf.value)


def _system_program(filename: str) -> Optional[Path]:
    """Accept only an existing executable directly inside the OS system folder."""
    if not re.fullmatch(
        r"[A-Za-z0-9_][A-Za-z0-9_-]{0,126}\.exe", filename, re.I | re.ASCII
    ):
        return None
    root = _system_directory()
    path = root / filename
    if not path.is_file() or path.resolve() != root.resolve() / filename:
        return None
    return path


def _shared_links(root, depth=3):
    """Enumerate local Start shortcuts without descending into reparse points."""
    import stat

    with os.scandir(root) as entries:
        for entry in entries:
            attrs = entry.stat(follow_symlinks=False).st_file_attributes
            if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            if entry.is_dir(follow_symlinks=False):
                if depth:
                    yield from _shared_links(entry.path, depth - 1)
            elif entry.name.lower().endswith(".lnk"):
                yield Path(entry.path)


def _shell_rows(shell):
    def text(value):
        # Shell property variants can include objects bound to this apartment.
        return value if isinstance(value, str) else None

    folder = shell.NameSpace("shell:AppsFolder")
    if not folder:
        raise ComputerError("Windows could not open the Start menu app list.")
    items = folder.Items()
    rows = []
    for index in range(items.Count):
        item = items.Item(index)
        rows.append(
            {
                "name": text(item.Name),
                "id": text(item.Path),
                "target": text(item.ExtendedProperty("System.Link.TargetParsingPath")),
                "package": text(
                    item.ExtendedProperty("System.AppUserModel.PackageInstallPath")
                ),
            }
        )
    # A redirected LocalAppData can hide Win32 apps from AppsFolder.
    if any(row["id"] and "!" not in row["id"] for row in rows):
        return rows
    shared = shell.NameSpace(23)  # CSIDL_COMMON_PROGRAMS
    if not shared:
        return rows
    for path in _shared_links(shared.Self.Path):
        directory = shell.NameSpace(str(path.parent))
        if not directory:
            continue
        link = directory.ParseName(path.name)
        if not link:
            continue
        app_id = text(link.ExtendedProperty("System.AppUserModel.ID"))
        target = link.ExtendedProperty("System.Link.TargetParsingPath")
        if not app_id:
            # Some Windows utilities have no explicit AppUserModel ID. A
            # redirected profile can also lack the associated AppsFolder ID.
            # Do not follow a shortcut, supply arguments, or cache its path.
            if not isinstance(target, str) or link.ExtendedProperty(
                "System.Link.Arguments"
            ) not in (None, ""):
                continue
            path = Path(target)
            if path.parent != _system_directory() or _system_program(path.name) != path:
                continue
            rows.append(
                {"name": text(link.Name), "system_program": path.name, "shared": True}
            )
            continue
        if (
            isinstance(target, str)
            and re.fullmatch(r"[A-Za-z]:\\[^:]*\.exe", target, re.I)
            and Path(target).is_file()
        ):
            rows.append(
                {
                    "name": text(link.Name),
                    "id": app_id,
                    "target": target,
                    "shared": True,
                }
            )
    return rows


def _read_start_apps() -> List[Dict[str, Any]]:
    """Read AppsFolder without a PowerShell process or a cross-thread COM proxy."""

    def read():
        from comtypes.client import CreateObject

        return _shell_rows(CreateObject("Shell.Application", dynamic=True))

    try:
        return _INVENTORY.call(read, timeout=INDEX_BUILD_TIMEOUT)
    except ComputerError:
        raise
    except Exception as exc:
        # Do not copy private shortcut paths or application names into logs.
        raise ComputerError(
            f"Windows could not read the installed apps ({type(exc).__name__})."
        ) from exc


def build_rows(raw: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Raw shell rows -> index rows with executable and category."""
    rows = []
    unreadable = 0
    # Shared shortcuts are discovery metadata only. Never launch a shortcut
    # path or pass its arguments to the executable.
    seen = {
        str(item.get("id") or "").casefold() for item in raw if not item.get("shared")
    }
    for item in raw:
        name = str(item.get("name") or "").strip()
        app_id = str(item.get("id") or "").strip()
        if not name or app_id.startswith("system32:"):
            continue
        filename = item.get("system_program")
        if item.get("shared") and not app_id and isinstance(filename, str):
            if not _system_program(filename):
                continue
            app_id = "system32:" + filename
            if app_id.casefold() in seen:
                continue
            seen.add(app_id.casefold())
            item = dict(item, target=filename)
        elif not app_id:
            continue
        elif item.get("shared"):
            if (
                app_id.casefold() in seen
                or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", app_id)
                or not re.fullmatch(
                    r"[A-Za-z]:\\[^:]*\.exe", str(item.get("target") or ""), re.I
                )
            ):
                continue
            seen.add(app_id.casefold())
        exe = exe_from_target(app_id, item.get("target"))
        package = item.get("package")
        if exe is None and package and "!" in app_id:
            manifest = Path(str(package)) / "AppxManifest.xml"
            try:
                exe = exe_from_manifest(
                    manifest.read_text(encoding="utf-8"), app_id.split("!", 1)[1]
                )
            except (OSError, ValueError) as e:
                unreadable += 1
                log.debug("App manifest not readable: %s", type(e).__name__)
        rows.append(
            {
                "name": name,
                "id": app_id,
                "exe": exe,
                "category": category_of(exe, name),
            }
        )
    if unreadable:
        log.info(
            "%d app manifests could not be read; those apps are keyed by name",
            unreadable,
        )
    return assign_keys(rows)


class AppIndex:
    """The on-disk index of installed apps, kept parsed in memory.

    The file is re-read only when its modification time changes (another GAIA
    process rebuilt it). It is built in the foreground only when there is no
    index at all or a targeted search misses. Ordinary listings serve a
    stale index while a background thread rebuilds it.
    """

    def __init__(
        self,
        path: Optional[Path] = None,
        reader: Callable[[], List[Dict[str, Any]]] = _read_start_apps,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._path = path
        self._reader = reader
        self._clock = clock
        self._lock = threading.Lock()
        self._build_lock = threading.Lock()
        self._rows: Optional[List[Dict[str, Any]]] = None
        self._by_key: Dict[str, Dict[str, Any]] = {}
        self._built = 0.0
        self._mtime: Optional[int] = None
        self._refreshing = False
        self.last_error: Optional[str] = None

    @property
    def path(self) -> Path:
        return self._path or index_path()

    def _file_mtime(self) -> Optional[int]:
        try:
            return self.path.stat().st_mtime_ns
        except FileNotFoundError:
            return None

    def _set(self, rows: List[Dict[str, Any]], built: float, mtime: Optional[int]):
        self._rows, self._built, self._mtime = rows, built, mtime
        self._by_key = {r["key"]: r for r in rows}

    def _load(self, mtime: int) -> bool:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False
        except (OSError, json.JSONDecodeError) as e:
            log.warning(
                "The app index at %s is unreadable (%s); rebuilding it", self.path, e
            )
            return False
        if data.get("version") != INDEX_VERSION or not isinstance(
            data.get("apps"), list
        ):
            return False
        # Keep the live window snapshot usable when the file we just
        # published (or another identical scan) wins the race.
        if self._rows == data["apps"]:
            self._built = float(data.get("built") or 0)
            self._mtime = mtime
        else:
            self._set(data["apps"], float(data.get("built") or 0), mtime)
        return True

    def _ensure(self, max_age: Optional[float] = None) -> None:
        """Share a shell scan across simultaneous cold starts, misses and refreshes."""
        with self._build_lock:
            if self._current():
                with self._lock:
                    built = self._built
                if max_age is None or not is_stale(built, self._clock(), max_age):
                    return
            self._rebuild()

    def refresh_on_miss(self) -> None:
        """Pick up a newly installed app without waiting for the daily refresh."""
        self._ensure(MISS_REFRESH_SECONDS)

    def build(self) -> List[Dict[str, Any]]:
        with self._build_lock:
            return self._rebuild()

    def _rebuild(self) -> List[Dict[str, Any]]:
        """Read the Start menu now and write the index. Raises :class:`ComputerError`."""
        started = time.monotonic()
        rows = build_rows(self._reader())
        built = self._clock()
        from gaia.utils.file_lock import write_text_atomic

        try:
            write_text_atomic(
                self.path,
                json.dumps({"version": INDEX_VERSION, "built": built, "apps": rows}),
            )
        except OSError as exc:
            raise ComputerError(
                f"Could not save the installed-app index: {exc}"
            ) from exc
        with self._lock:
            # Another session may have published after our rename. Load the
            # winner on next access instead of attributing its mtime to our rows.
            self._set(rows, built, None)
            self.last_error = None
        log.info(
            "Indexed %d installed apps in %.1f s", len(rows), time.monotonic() - started
        )
        return rows

    def _refresh_in_background(self) -> None:
        def run() -> None:
            try:
                self._ensure(STALE_SECONDS)
            except ComputerError as e:
                self.last_error = str(e)
                log.warning(
                    "Refreshing the app index failed; keeping the old one: %s", e
                )
            finally:
                with self._lock:
                    self._refreshing = False

        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True
        threading.Thread(target=run, name="gaia-app-index", daemon=True).start()

    def _current(self) -> bool:
        """Make the in-memory index match the file. False when there is no index."""
        mtime = self._file_mtime()
        with self._lock:
            if self._rows is not None and (mtime is None or mtime == self._mtime):
                return True
            if mtime is not None and self._load(mtime):
                return True
            return self._rows is not None

    def rows(self) -> List[Dict[str, Any]]:
        """The index, building it once when there is none."""
        if not self._current():
            self._ensure()
        with self._lock:
            assert self._rows is not None
            rows, built = self._rows, self._built
        if is_stale(built, self._clock()):
            self._refresh_in_background()
        return rows

    def row(self, key: str) -> Optional[Dict[str, Any]]:
        """One index row by key, without touching the running apps."""
        if not self._current():
            self._ensure()
        with self._lock:
            return self._by_key.get(key)


# -- live state ------------------------------------------------------------------


def _desktop() -> Any:
    from gaia.computer.providers.windows.windows import _Desktop

    return _Desktop()


def _running_processes() -> Dict[str, List[Any]]:
    """Executable key -> running processes with that executable, in one pass."""
    import psutil

    out: Dict[str, List[Any]] = {}
    for proc in psutil.process_iter(["name"]):
        name = proc.info.get("name")
        if name:
            out.setdefault(app_key(name), []).append(proc)
    return out


def _mine(procs: Iterable[Any]) -> List[Any]:
    """The processes that run as the current user."""
    import psutil

    try:
        me = psutil.Process().username()
    except psutil.Error as e:
        raise ComputerError(f"Could not read the current user's name: {e}") from e
    out = []
    for p in procs:
        try:
            if p.username() == me:
                out.append(p)
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            # Another user's process, or one running as administrator.
            continue
    return out


def launched_window(
    exe: Optional[str],
    before: Collection[int],
    front_before: int,
    windows: Sequence[Any],
) -> Optional[Any]:
    """The window that shows a launch worked, or None.

    Only a window of the launched program counts: a new one, or (for an app
    that keeps one window) its existing window newly brought to the front.
    """
    if not exe:
        return None
    for w in windows:
        if w.app == exe and w.hwnd not in before:
            return w
    for w in windows:
        if w.focused and w.app == exe and w.hwnd != front_before:
            return w
    return None


_STRICTNESS = (TIER_NEVER, TIER_VIEW, TIER_CLICK, TIER_CONFIRM, TIER_FULL)


def control_of(exe: Optional[str], key: str, name: str) -> str:
    """The strictest grant tier any of the app's names gets from the gate."""
    tiers = {tier_of(exe or key), tier_of(key), tier_of(slug(name))}
    return min(tiers, key=_STRICTNESS.index)


def _protected(exe: str) -> bool:
    """GAIA itself, the program GAIA runs in, and processes Windows needs."""
    return exe in GAIA_APPS or exe in _SYSTEM_CRITICAL or exe == app_key(sys.executable)


# -- the provider ------------------------------------------------------------


class AppProvider(Provider):
    """Installed and running apps: find, launch, quit, force quit."""

    kinds = ("app",)
    level = Level.SYSTEM
    app_bound = True

    def __init__(
        self,
        index: Optional[AppIndex] = None,
        hint_fn: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        """Args:
        index: The installed-app index; the default lives in GAIA's home.
        hint_fn: App key -> one sentence for the model about that app (for
            example, that a connector reaches it better), or None.
        """
        self.index = index or AppIndex()
        self._hint_fn = hint_fn
        self._desk = None
        self._snap_lock = threading.Lock()
        self._snap: Optional[tuple] = None

    def available(self) -> bool:
        return sys.platform == "win32"

    # -- state ---------------------------------------------------------------

    def _windows(self) -> List[Any]:
        from gaia.computer.providers.windows.windows import _DpiAware

        if self._desk is None:
            self._desk = _desktop()
        with _DpiAware():
            return self._desk.windows()

    def describe_primary_screen(self, question: str) -> str:
        """Inspect a single live frame locally. Never expose the image as a tool result."""
        from PIL import ImageGrab

        from gaia.computer.providers.windows import icons
        from gaia.computer.providers.windows.windows import _DpiAware, _overlap

        if self._desk is None:
            self._desk = _desktop()

        def checked_bounds():
            primary = [m.rect for m in self._desk.monitors() if m.primary]
            if len(primary) != 1:
                raise ComputerError("Could not identify the primary display.")
            for w in self._desk.windows():
                if w.state == "minimized" or not _overlap(w.rect, primary[0]):
                    continue
                if not w.app or tier_of(w.app) == TIER_NEVER:
                    raise ComputerError("Protected window on the primary display.")
            return primary[0]

        with _DpiAware():
            bounds = checked_bounds()
            try:
                # Pillow defaults to the primary display on Windows. Avoid
                # capturing and cropping a second monitor even temporarily.
                frame = ImageGrab.grab(all_screens=False)
            except OSError as exc:
                raise ComputerError("Could not capture the primary display.") from exc
            try:
                left, top, right, bottom = bounds
                if (
                    frame.size != (right - left, bottom - top)
                    or checked_bounds() != bounds
                ):
                    raise ComputerError("The primary display changed during capture.")
                if all(lo == hi for lo, hi in frame.getextrema()):
                    raise ComputerError("The primary display image is blank.")
                return icons.describe(frame, question, screen=True)
            finally:
                frame.close()

    def desktop_layout(self) -> Dict[str, Any]:
        """A fresh front-to-back snapshot, without titles, handles or content."""
        names = {
            "calculatorapp": "Calculator",
            "mspaint": "Paint",
            "chatgpt": "ChatGPT",
            "skydive": "Skydive",
            "microsoft.msn.weather": "Weather",
            "chrome": "Chrome",
            "msedge": "Edge",
            "explorer": "File Explorer",
            "notepad": "Notepad",
            "slack": "Slack",
            "claude": "Claude",
            "code": "Visual Studio Code",
            "ms-clock": "Clock",
            "time": "Clock",
            "systemsettings": "Settings",
            "outlook": "Outlook",
            "olk": "Outlook",
            "blender": "Blender",
        }
        layout = []
        partial = False
        for window in self._windows():
            if window.state == "minimized":
                continue
            key = window.app or ""
            if (
                not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+-]{0,55}", key)
                or tier_of(key) == TIER_NEVER
                or window.monitor < 1
                or len(layout) >= 32
            ):
                partial = True
                continue
            layout.append({"display": window.monitor, "app": names.get(key, key)})
        return {"layout": layout, "partial": partial}

    def _entries(self, fresh: bool = False) -> Dict[str, AppEntry]:
        """Installed apps joined with one process snapshot and one window listing.

        One verb asks several questions (describe, spec, get); they share a
        snapshot for :data:`SNAPSHOT_SECONDS` instead of rescanning the PC.
        """
        rows = self.index.rows()
        now = time.monotonic()
        with self._snap_lock:
            snap = self._snap
            if (
                not fresh
                and snap is not None
                and snap[3] is rows
                and now - snap[0] < SNAPSHOT_SECONDS
            ):
                return snap[1]
        procs = _running_processes()
        counts = Counter(w.app for w in self._windows() if w.app)
        entries = merge(rows, procs, dict(counts))
        with self._snap_lock:
            self._snap = (time.monotonic(), entries, procs, rows)
        return entries

    def _invalidate(self) -> None:
        with self._snap_lock:
            self._snap = None

    def _entry(self, address: str) -> AppEntry:
        kind, key = split_address(address)
        if kind != "app":
            raise NotFound(address)
        entry = self._entries().get(key)
        if entry is None:
            raise NotFound(
                address, "Use pc_find with kind 'app' to search installed apps."
            )
        return entry

    def _resource(self, e: AppEntry) -> Resource:
        control = control_of(e.exe, e.key, e.name)
        props: Dict[str, Any] = {
            "name": e.name,
            "running": e.is_open,
            "windows": e.windows,
            "control": control,
        }
        if e.category:
            props["category"] = e.category
        actions = []
        if control != TIER_NEVER:
            if e.launch_id or e.running:
                actions.append("launch")
            # Window attribution alone cannot identify a process to terminate.
            if e.running and e.exe:
                actions += ["quit", "force_quit"]
        # Nothing here is an app's content, so all of it may be shown.
        r = Resource(f"app:{e.key}", e.name, props, [], actions, public=list(props))
        if not e.exe:
            r.note = (
                "Windows does not say which program this runs, so GAIA cannot "
                "tell if it is running."
            )
        elif control == TIER_NEVER:
            r.note = "GAIA never opens, quits or controls this app."
        return add_hint(r, e.exe or e.key, self._hint_fn)

    def find(self, kind: str, query: str) -> List[Resource]:
        matches = rank_matches(self._entries().values(), query)
        if not matches and (query or "").strip().casefold() not in ("", "running"):
            self.index.refresh_on_miss()
            matches = rank_matches(self._entries().values(), query)
        return [self._resource(e) for e in matches]

    def describe(self, address: str) -> Resource:
        return self._resource(self._entry(address))

    def property_spec(self, address: str, name: str) -> Optional[PropertySpec]:
        if name in ("name", "running", "windows", "category", "control"):
            return PropertySpec(name)
        return None

    def action_spec(self, address: str, name: str) -> Optional[ActionSpec]:
        return self._action_spec(self._entry(address), name)

    @staticmethod
    def _action_spec(entry: AppEntry, name: str) -> Optional[ActionSpec]:
        if name in ("quit", "force_quit") and entry.windows and not entry.running:
            return ActionSpec(
                name,
                Risk.REFUSED,
                description="This window has no matching app process. Close its window directly.",
            )
        protected = _protected(entry.exe or entry.key) or (
            control_of(entry.exe, entry.key, entry.name) == TIER_NEVER
        )
        if name == "launch":
            if protected:
                return ActionSpec(
                    "launch",
                    Risk.REFUSED,
                    description="GAIA does not open itself, Windows' own processes, "
                    "or apps that hold passwords or money.",
                )
            return ActionSpec("launch", Risk.REVERSIBLE, description="Open the app.")
        if name == "quit":
            return ActionSpec(
                "quit",
                Risk.REFUSED if protected else Risk.CONSEQUENTIAL,
                description=(
                    "GAIA does not quit itself, Windows' own processes, or apps that "
                    "hold passwords or money."
                    if protected
                    else "Close every window of the app, as its X buttons do; it may ask to save."
                ),
            )
        if name == "force_quit":
            return ActionSpec(
                "force_quit",
                Risk.REFUSED if protected else Risk.CONSEQUENTIAL,
                description=(
                    "GAIA does not end itself, Windows' own processes, or apps that "
                    "hold passwords or money."
                    if protected
                    else "End the app's processes at once; unsaved work is lost."
                ),
            )
        return None

    def get(self, address: str, name: str) -> Any:
        props = self._resource(self._entry(address)).properties
        if name not in props:
            raise NotSupported(f"{address} has no property {name!r}.")
        return props[name]

    def app_of(self, address: str) -> Optional[str]:
        kind, key = split_address(address)
        if kind != "app":
            return None
        row = self.index.row(key)
        if row is not None:
            return row.get("exe") or key
        # Apps not in the Start menu are keyed by their executable.
        return key[: -len("-running")] if key.endswith("-running") else key

    def set(self, address: str, name: str, value: Any) -> Any:
        raise NotSupported(
            f"Apps have nothing to set; use the actions launch, quit or force_quit "
            f"on {address}, or set properties of its windows."
        )

    def capture(self, scope: str) -> Any:
        raise NotSupported(f"Apps have no saved state; scope {scope!r} is not theirs.")

    def restore(self, scope: str, state: Any) -> Dict[str, Any]:
        raise NotSupported(f"Apps have no saved state; scope {scope!r} is not theirs.")

    # -- actions -------------------------------------------------------------

    def act(self, address: str, action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        entry = self._entries(fresh=True).get(split_address(address)[1])
        if entry is None:
            raise NotFound(address, "The app is no longer listed.")
        try:
            return self._act(entry, address, action, args)
        finally:
            self._invalidate()

    def _act(
        self, entry: AppEntry, address: str, action: str, args: Dict[str, Any]
    ) -> Dict[str, Any]:
        # Use the fresh entry, even when classification saw a running process.
        spec = self._action_spec(entry, action)
        if spec is not None and spec.risk is Risk.REFUSED:
            raise NotSupported(f"{address}: {spec.description}")
        if action == "launch":
            return self._launch(entry, float(args.get("timeout", LAUNCH_TIMEOUT)))
        if action == "quit":
            return self._quit(entry, float(args.get("timeout", QUIT_TIMEOUT)))
        if action == "force_quit":
            return self._force_quit(entry)
        raise NotSupported(f"{address} has no action {action!r}.")

    def foreground_window(self, address: str) -> Optional[str]:
        """An open request is satisfied if this exact app is already in front.

        Keep explicit launch independent: it can request another instance.
        """
        entry = self._entry(address)
        if not entry.exe or control_of(entry.exe, entry.key, entry.name) == TIER_NEVER:
            return None
        for window in self._windows():
            if (
                window.focused
                and window.app == entry.exe
                and window.state != "minimized"
            ):
                return f"window:{window.hwnd}"
        return None

    def reuse_desktop_window(self, address: str, controls) -> Optional[Dict[str, Any]]:
        """Handle open for an ordinary desktop app without launching a duplicate."""
        entry = self._entry(address)
        if (
            not entry.exe
            or "!" in (entry.launch_id or "")
            or libreoffice.launcher(entry.launch_id, entry.exe)
            or control_of(entry.exe, entry.key, entry.name) != TIER_FULL
        ):
            return None
        windows = [w for w in self._windows() if w.app == entry.exe]
        if not windows:
            return None
        if len(windows) != 1:
            raise ComputerError(
                "Several windows are already open. Specify a document title."
            )
        window = windows[0]
        if window.state == "minimized":
            return None
        hwnd, pid = window.hwnd, window.pid
        win = controls.win

        def verify():
            if (
                not pid
                or win.pid(hwnd) != pid
                or controls._window_app(hwnd) != entry.exe
            ):
                raise ComputerError("The app window changed before activation.")
            popup = win.user32.GetLastActivePopup(hwnd)
            if popup and popup != hwnd and win.user32.IsWindowVisible(popup):
                raise ComputerError("A dialog needs attention in the requested app.")

        verify()
        if not win.foreground():
            # No foreground input target, for example on an inactive desktop.
            # A unique live window can be inspected but activation is unverified.
            return {
                "address": address,
                "running": True,
                "reused": True,
                "note": (
                    "One window is already open. No launch or activation was sent. "
                    "Inspect its controls."
                ),
            }
        check = controls.input_guard.begin() if controls.input_guard else None
        if check:
            check()
        verify()
        if not controls.focus_window(hwnd, check, activation_only=True):
            raise ComputerError("Windows did not bring the existing app to the front.")
        if win.pid(hwnd) != pid or self.foreground_window(address) != f"window:{hwnd}":
            raise ComputerError("The requested window is not in front.")
        return {
            "address": address,
            "window": f"window:{hwnd}",
            "running": True,
            "confirmed": True,
            "reused": True,
            "detail": "Brought the existing window to the front.",
        }

    def activate_packaged_window(self, address: str, controls) -> Optional[str]:
        """Bring an existing packaged app or Office component forward."""
        entry = self._entry(address)
        component = libreoffice.launcher(entry.launch_id, entry.exe)
        if (
            not entry.exe
            or not entry.launch_id
            or ("!" not in entry.launch_id and not component)
            or control_of(entry.exe, entry.key, entry.name) == TIER_NEVER
        ):
            return None
        windows = [w for w in self._windows() if w.app == entry.exe]
        if entry.exe == "calculatorapp" or component:
            # These launchers create a new window every time. For an app-level
            # open, reuse the frontmost visible frame in desktop stacking order.
            # This grants no control reference for subsequent keypad actions.
            windows = [w for w in windows if w.state != "minimized"][:1]
        if len(windows) != 1 or windows[0].state == "minimized":
            return None
        hwnd = windows[0].hwnd
        guard = controls.input_guard
        check = guard.begin() if guard else None
        if check:
            check()
        if controls._window_app(hwnd) != entry.exe:
            raise ComputerError("The app window changed before activation.")
        target = hwnd
        if component:
            # Impress opens an owned template picker. Windows routes focus
            # to that dialog, while the document remains the app's root.
            win = controls.win
            popup = win.user32.GetLastActivePopup(hwnd)
            if popup and popup != hwnd and win.user32.IsWindowVisible(popup):
                if (
                    win.user32.GetAncestor(popup, 3) != hwnd  # GA_ROOTOWNER
                    or win.pid(popup) != windows[0].pid
                    or win.pid(hwnd) != windows[0].pid
                ):
                    raise ComputerError("The app dialog changed before activation.")
                target = popup
        if not controls.focus_window(target, check, activation_only=True):
            raise ComputerError("Windows did not bring the existing app to the front.")
        if self.foreground_window(address) != f"window:{hwnd}":
            raise ComputerError("The requested window is not in front.")
        return f"window:{hwnd}"

    def _launch(self, entry: AppEntry, timeout: float) -> Dict[str, Any]:
        timeout = max(1.0, min(timeout, 120.0))
        # A redirected profile may list the shared Start menu ID while
        # AppsFolder cannot launch it. Never run a shortcut or its arguments.
        component = libreoffice.launcher(entry.launch_id, entry.exe)
        if component:
            target = str(component)
        elif entry.launch_id and entry.launch_id.startswith("system32:"):
            filename = entry.launch_id.removeprefix("system32:")
            program = _system_program(filename)
            if not program or app_key(filename) != entry.exe:
                raise NotSupported(
                    "The indexed Windows program changed. Refresh the app list."
                )
            target = str(program)
        else:
            target = (
                f"shell:AppsFolder\\{entry.launch_id}"
                if entry.launch_id
                else self._exe_path(entry)
            )
        if not target:
            raise NotSupported(f"app:{entry.key} has no way to be launched.")
        windows = self._windows()
        before = {w.hwnd for w in windows}
        front_before = next((w.hwnd for w in windows if w.focused), 0)
        pids_before = {p.pid for p in _running_processes().get(entry.exe or "", [])}
        try:
            if (
                not entry.launch_id
                or component
                or entry.launch_id.startswith("system32:")
            ):
                app_launch.open_program(Path(target))
            else:
                # Windows-only API for an installed Start menu entry.
                os.startfile(target)  # noqa: S606  # pylint: disable=no-member
        except OSError as e:
            raise ComputerError(
                f"Windows could not open {entry.name}: {e}. The app may have been "
                "uninstalled; search again with pc_find."
            ) from e
        log.info("Launched app:%s", entry.key)
        if not entry.exe:
            return {
                "confirmed": False,
                "detail": f"Windows was asked to open {entry.name}, but it does not "
                "say which program that runs, so GAIA cannot confirm it opened. "
                "Check with pc_find kind 'window'.",
            }
        started = time.monotonic()
        deadline = started + timeout
        process_seen: Optional[float] = None
        while True:
            time.sleep(0.15)
            windows = self._windows()
            new = launched_window(entry.exe, before, front_before, windows)
            if new is not None:
                out = {
                    "confirmed": True,
                    "window": f"window:{new.hwnd}",
                    "seconds": round(time.monotonic() - started, 2),
                }
                if new.hwnd not in before:
                    return out
                out["detail"] = "It was already running; its window is in front now."
                return out
            now = time.monotonic()
            # LibreOffice's launcher exits after handing off to a shared
            # process. Its PID alone cannot confirm a presentation opened.
            if process_seen is None and not component:
                pids = {p.pid for p in _running_processes().get(entry.exe, [])}
                if pids - pids_before:
                    process_seen = now
            if process_seen is not None and now - process_seen >= WINDOW_GRACE:
                return {
                    "confirmed": True,
                    "detail": "The app is running but has not shown a window.",
                }
            if now >= deadline:
                return {
                    "confirmed": process_seen is not None,
                    "detail": f"No window or new process of {entry.name} appeared "
                    f"within {timeout:.0f} s.",
                }

    def _exe_path(self, entry: AppEntry) -> Optional[str]:
        import psutil

        for proc in _running_processes().get(entry.exe or "", []):
            try:
                return proc.exe()
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied as e:
                raise ComputerError(
                    f"Windows would not say where {entry.name} is installed; it may "
                    "run as administrator. Ask the user to open it."
                ) from e
        return None

    def _quit(self, entry: AppEntry, timeout: float) -> Dict[str, Any]:
        from gaia.computer.providers.windows.windows import WM_CLOSE, _api

        if not entry.exe:
            raise NotSupported(f"GAIA cannot tell which program app:{entry.key} runs.")
        timeout = max(1.0, min(timeout, 60.0))
        windows = [w for w in self._windows() if w.app == entry.exe]
        if not windows:
            if entry.exe in _running_processes():
                return {
                    "confirmed": False,
                    "detail": f"{entry.name} has no windows to close; it runs in the "
                    "background. force_quit ends it, losing unsaved work.",
                }
            return {"confirmed": True, "detail": "It was not running."}
        if entry.exe not in _running_processes():
            raise NotSupported("The window no longer has a matching app process.")
        blocked = [w for w in windows if not w.controllable]
        if blocked:
            raise NotSupported(
                f"{entry.name} runs as administrator; GAIA cannot close it. Ask the user."
            )
        api = _api()
        for w in windows:
            if not api.PostMessageW(w.hwnd, WM_CLOSE, 0, 0):
                raise ComputerError(
                    f"Windows could not send the close request to {entry.name}."
                )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.2)
            if entry.exe not in _running_processes() and not any(
                w.app == entry.exe for w in self._windows()
            ):
                log.info("Quit app:%s", entry.key)
                return {"confirmed": True, "running": False}
        left = sum(1 for w in self._windows() if w.app == entry.exe)
        return {
            "confirmed": False,
            "detail": (
                f"{left} window(s) of {entry.name} are still open; it may be asking to "
                "save changes."
                if left
                else f"Its windows closed but {entry.name} is still running in the "
                "background (for example in the notification area)."
            ),
        }

    def _force_quit(self, entry: AppEntry) -> Dict[str, Any]:
        import psutil

        if not entry.exe:
            raise NotSupported(f"GAIA cannot tell which program app:{entry.key} runs.")
        if _protected(entry.exe):
            raise NotSupported(f"GAIA does not end {entry.exe}.")
        procs = [
            p
            for p in _mine(_running_processes().get(entry.exe, []))
            if p.pid != os.getpid()
        ]
        if not procs:
            if any(w.app == entry.exe for w in self._windows()):
                raise NotSupported("The window has no matching process I can close.")
            return {"confirmed": True, "detail": "It was not running."}
        for p in procs:
            try:
                p.terminate()
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied as e:
                raise ComputerError(
                    f"Windows denied ending {entry.name}; it may run as administrator. "
                    "Ask the user to close it."
                ) from e
        _, alive = psutil.wait_procs(procs, timeout=FORCE_QUIT_TIMEOUT)
        log.info("Force quit app:%s (%d processes)", entry.key, len(procs))
        if alive:
            return {
                "confirmed": False,
                "detail": f"{len(alive)} process(es) of {entry.name} did not end.",
            }
        if any(w.app == entry.exe for w in self._windows()):
            return {"confirmed": False, "detail": "An app window is still open."}
        return {"confirmed": True, "ended": len(procs), "running": False}
