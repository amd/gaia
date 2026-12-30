# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
GAIA Uninstall Command

Implements ``gaia uninstall`` with tiered cleanup. Designed to be the single
implementation called by every desktop installer platform (NSIS, DMG, DEB,
AppImage) via a subprocess call.

Tiers:
    * Default (no flags)  — print a friendly help message, touch nothing.
      Tier 1 (removing the Electron app binaries / shortcuts / registry
      entries) is always the responsibility of the platform's native
      uninstaller; this command only owns the shared Python-side state.
    * ``--venv``          — Tier 2: remove ``~/.gaia/venv/``.
    * ``--purge``         — Tier 3: venv + chat data + documents + the embedded
      Lemonade runtime + what GAIA learned and stored (memory, file, code and
      scratchpad indexes, goals, sessions, chat summaries, transcripts,
      screenshots, schedules, automations, paired devices, permissions,
      ``config.json``, caches) + installed
      agents + electron config, logs and state files + the one-line
      installer's ``bin/`` + agent ``traces/`` + the daemon's ``host/`` state
      (custody store included; the daemon is stopped first). It also clears
      GAIA's sign-ins and API keys from the OS credential store and removes
      the desktop app's ``~/.local/bin/gaia`` shim when it points into this
      GAIA home. When purging the default ``~/.gaia``, it also removes the
      installer's ``# Added by GAIA installer`` shell rc lines, or its Windows
      user PATH entries. Always keeps ``~/.gaia/`` itself and the connector
      setup in it (``mcp_servers.json``, ``connectors/``, the MCP server
      secrets that file references) plus the user's own ``skills/``, eval
      scenarios and agent export; the plan names everything it keeps.

Opt-in extras (only valid alongside ``--purge``):
    * ``--purge-lemonade`` — best-effort removal of a system-wide Lemonade
      Server (GAIA's own goes with ``--purge``).
    * ``--purge-models``   — remove only the legacy Lemonade model cache.
    * ``--purge-hf-cache`` — remove the HuggingFace hub cache (restores the
      legacy ``gaia uninstall --models`` cleanup capability).

Flags:
    * ``--dry-run`` — print paths that would be removed, touch nothing.
    * ``--yes``     — skip the interactive confirmation prompt. Required for
      CI / scripted use. Auto-detected when ``stdin`` is not a TTY so that
      silent NSIS uninstall and Debian ``postrm`` flows work without the
      flag. NOTE: ``--purge`` on a non-TTY stdin still requires an explicit
      ``--yes`` to avoid accidental user-data deletion from pipes / cron.

Environment:
    * ``GAIA_HOME``, else ``GAIA_CONFIG_DIR`` — override the location of
      ``~/.gaia`` (see :func:`gaia.home.gaia_home`). Every tier that deletes
      into it first checks that it is not the user's home directory, a
      directory containing it, a drive root, or a folder every program shares
      (``~/.config``), and that it carries some sign GAIA owns it —
      see :func:`_assert_purgeable_home`.
    * ``HF_HUB_CACHE`` / ``HF_HOME`` — standard HuggingFace cache overrides,
      respected by ``--purge-hf-cache``. The folder one of them names is
      refused when it is a drive root, holds the user's home directory, or
      has contents Hugging Face didn't create. See :func:`_assert_purgeable_hub`.

Exit codes:
    * 0  — success, dry-run, or no-op
    * 1  — user aborted at the confirmation prompt, or refused a dangerous
           non-interactive ``--purge`` or a model cleanup that cannot be done
    * 2  — filesystem error (permission denied, unreadable path, ...)
    * 64 — usage error (invalid flag combination, or a ``GAIA_HOME`` that
           does not name a GAIA-owned directory). Matches BSD ``EX_USAGE``
           so NSIS / ``postrm`` can tell "bad invocation" from "I/O broken"
           and avoid reinstall retries.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import ntpath
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Literal, Optional

from gaia.config import (
    GAIA_HOME_HOLDS_USER_HOME,
    GAIA_HOME_IS_FS_ROOT,
    DamagedConfigError,
    UnsafeGaiaHomeError,
    unsafe_gaia_home_reason,
)
from gaia.home import default_gaia_home, env_path
from gaia.home import gaia_home as configured_gaia_home
from gaia.installer._stdin import stdin_is_tty
from gaia.log_rotation import log_family

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Exit codes
# ---------------------------------------------------------------------------

EXIT_OK = 0
EXIT_ABORTED = 1
EXIT_FS_ERROR = 2
# BSD sysexits EX_USAGE. Distinct from EXIT_FS_ERROR so silent uninstallers
# (NSIS, Debian postrm) can tell a bad flag combination from a real I/O
# failure and avoid "failed, retry" loops on misuse.
EXIT_USAGE = 64


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------


def _home_variable() -> Optional[str]:
    """The environment variable that chose the GAIA home, if one did."""
    for name in ("GAIA_HOME", "GAIA_CONFIG_DIR"):
        if os.environ.get(name, "").strip():
            return name
    return None


def _gaia_home(home: Optional[Path] = None) -> Path:
    """Return the GAIA home directory.

    :func:`gaia.home.gaia_home` when the environment chose one (resolved),
    else ``<home>/.gaia`` where ``home`` is the passed-in override or
    ``Path.home()``.
    """
    if _home_variable():
        return configured_gaia_home().resolve()
    return default_gaia_home(home)


def _lemonade_models_dir(home: Optional[Path] = None) -> Path:
    """Return the Lemonade models cache directory.

    On Windows the cache lives under ``%LOCALAPPDATA%\\lemonade\\models``
    when that env var is set; otherwise we fall back to the
    POSIX-style ``~/.cache/lemonade/models`` which also works on macOS and
    Linux.
    """
    if sys.platform.startswith("win"):
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / "lemonade" / "models"
    base = home if home is not None else Path.home()
    return base / ".cache" / "lemonade" / "models"


def _huggingface_cache_dir(home: Optional[Path] = None) -> Path:
    """Return the HuggingFace hub cache directory.

    Many GAIA models (sentence-transformers, embedding models, etc.) are
    downloaded into the standard HuggingFace cache rather than Lemonade's
    cache. The location follows ``huggingface_hub``'s own resolution, on
    every OS (Windows included):

      * ``HF_HUB_CACHE`` if set
      * Otherwise ``HF_HOME/hub`` if ``HF_HOME`` is set
      * Otherwise ``~/.cache/huggingface/hub``

    Restoring the cleanup capability that the legacy
    ``gaia uninstall --models`` flag provided before Phase D's refactor.
    """
    hf_hub_cache = os.environ.get("HF_HUB_CACHE")
    if hf_hub_cache:
        return Path(hf_hub_cache)
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        return Path(hf_home) / "hub"
    base = home if home is not None else Path.home()
    return base / ".cache" / "huggingface" / "hub"


def _venv_paths(home: Optional[Path] = None) -> List[Path]:
    """Paths that belong to Tier 2 (``--venv``)."""
    gaia = _gaia_home(home)
    return [gaia / "venv"]


_SQLITE_SIDECARS = ("", "-wal", "-shm", "-journal")

# What GAIA learned and stored for the user, plus agents and caches it fetched.
_USER_DATA_NAMES = (
    *(
        f"{db}{suffix}"
        for db in (
            "memory.db",
            # What gaiacpp remembered before both agents shared memory.db.
            "memory-cpp.db",
            "file_index.db",
            "scratchpad.db",
            "goals.db",
            "tavily_cache.db",
        )
        for suffix in _SQLITE_SIDECARS
    ),
    "memory_settings.json",
    "config.json",
    "sessions",
    "history_summaries",
    "transcripts",
    "screenshots",
    # Pictures pasted into the TUI.
    "paste",
    "failures",
    "schedules.toml",
    "automations",
    "code_index",
    "discord",
    "slack",
    "slack.pid",
    "telegram.pid",
    "mcp.pid",
    "engineering",
    # Keys and tokens that let a phone or another app in.
    "devices",
    "agent-ui-token",
    "agent-ui-mcp-token",
    "tui-mcp-token",
    # What the user allowed GAIA to do.
    "always_allow.json",
    "security",
    "project_trust.json",
    "policy.json",
    "skill-preferences",
    "skill-temp",
    "gateway.json",
    "gpu_memory.json",
    "model-prices.json",
    "agent-manifest.json",
    # The speaker-labelling model; Lemonade's models are --purge-models.
    "models",
    "mcp",
    "run",
    "init.lock",
    "setup-report.json",
    "setup_state.json",
    "whats_new.json",
    # The agent browser's saved website sign-ins.
    "browser",
    # Undo copies of files the agent changed — the user's own file contents.
    "snapshots",
    "agents",
    "tui",
    "ui",
    "cache",
    "logs",
    "seeder",
    "catalog-cache.json",
    "backend.pid",
    "backend-pids",
    "crash-log.json",
    "notifications.json",
    "tray-config.json",
    "update-config.json",
    "update-attempt.json",
    "last-working-version.json",
)

#: Entries GAIA writes that ``--purge`` keeps, and why.
_KEPT_ON_PURPOSE = {
    "mcp_servers.json": "connector setup",
    "mcp.json": "connector setup",
    "connectors": "connector setup",
    "skills": "the user's own skills",
    "eval": "eval scenarios and documents the user wrote",
    "workspace-set-aside": "files taken out of the user's projects, maybe the only copy",
    "export.zip": "a copy of their agents the user asked for",
}

# What GAIA leaves beside one of its files: locks, unread or damaged copies
# set aside, and the bundles `gaia diagnostics` writes.
_COMPANION_RE = re.compile(
    r"(?:"
    + "|".join(re.escape(name) for name in _USER_DATA_NAMES)
    + r")(?:\.lock|\.lock\.d|\.daemon\.lock|\.unread|\.unreadable|\.damaged-.+)"
    r"|(?:config|memory)\.damaged-.+"
    r"|\.repair-.+"
    r"|diagnostics-.+\.tgz"
)


def _companion_paths(gaia: Path) -> List[Path]:
    """Entries of *gaia* matching :data:`_COMPANION_RE`."""
    try:
        return sorted(p for p in gaia.iterdir() if _COMPANION_RE.fullmatch(p.name))
    except (FileNotFoundError, NotADirectoryError):
        return []


def _purge_paths(home: Optional[Path] = None) -> List[Path]:
    """Paths that belong to Tier 3 (``--purge``).

    ``--purge`` implies ``--venv``. We keep ``~/.gaia/`` itself so other
    tooling that lives alongside us (e.g. MCP config) is preserved.
    """
    gaia = _gaia_home(home)
    return [
        gaia / "venv",
        gaia / "chat",
        gaia / "documents",
        gaia / "lemonade",
        *(gaia / name for name in _USER_DATA_NAMES),
        *_companion_paths(gaia),
        gaia / "electron-config.json",
        gaia / "gaia.log",
        *(p for p in log_family(gaia / "gaia.log") if p != gaia / "gaia.log"),
        gaia / "gaia.log.lock",
        gaia / "electron-install-state.json",
        gaia / "electron-install.log",
        gaia / "electron-install.log.prev",
        gaia / "electron-main.log",
        gaia / "electron-updater.log",
        gaia / "electron-startup-failures.json",
        gaia / "bin",
        # The frozen gaia the one-line installer keeps, and an AppImage's copy.
        gaia / "core",
        gaia / "app-core",
        gaia / "traces",
        # Data the removed email agent left behind; nothing reads it any more.
        gaia / "email",
    ]


#: Names the desktop app's Electron data folder has gone by: the packaged
#: app's product name, and the one a source checkout runs under.
_DESKTOP_APP_DATA_NAMES = ("GAIA", "GAIA Agent UI")

#: What the desktop app's browser pane keeps there: the site cookies, storage
#: and sign-ins of its persistent session, and the recent-pages list.
_DESKTOP_BROWSER_DATA = (
    Path("Partitions") / "gaia-browser-pane",
    Path("browser-pane-recent.json"),
)


def _desktop_app_data_dirs(home: Optional[Path] = None) -> List[Path]:
    """Where Electron keeps the desktop app's data (``app.getPath("userData")``)."""
    base = home if home is not None else Path.home()
    if _is_windows():
        appdata = os.environ.get("APPDATA") if home is None else None
        root = Path(appdata) if appdata else base / "AppData" / "Roaming"
    elif sys.platform == "darwin":
        root = base / "Library" / "Application Support"
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME") if home is None else None
        root = Path(xdg) if xdg else base / ".config"
    return [root / name for name in _DESKTOP_APP_DATA_NAMES]


def _desktop_browser_data(home: Optional[Path] = None) -> List[Path]:
    """The browser pane's saved sessions and history that exist on disk.

    The desktop uninstaller keeps the app's data folder, so these would
    otherwise survive a purge with the user's website sign-ins in them.
    """
    return [
        folder / item
        for folder in _desktop_app_data_dirs(home)
        for item in _DESKTOP_BROWSER_DATA
        if _exists(folder / item)
    ]


def _daemon_host_dir() -> Path:
    """The daemon's state directory (see :func:`gaia.daemon.paths.host_dir`)."""
    from gaia.daemon import paths

    return paths.host_dir()


def _purges_installer_home(home: Optional[Path] = None) -> bool:
    """Whether this purge targets the directory the installer's PATH edits name.

    With ``GAIA_HOME`` pointing elsewhere, the rc/PATH entries still serve the
    untouched ``~/.gaia`` install, so removing them would break it.
    """
    return _gaia_home(home).resolve(strict=False) == default_gaia_home(home).resolve(
        strict=False
    )


# ---------------------------------------------------------------------------
# Desktop app shim and OS credential store
# ---------------------------------------------------------------------------

# Exactly what the desktop app's backend-installer.cjs writes.
_SHIM_RE = re.compile(r'#!/bin/sh\nexec "([^"\n]+)" "\$@"\n')


def _desktop_shim_path(home: Optional[Path] = None) -> Path:
    """Where the desktop app creates its ``gaia`` shim on Linux and macOS."""
    xdg_bin = os.environ.get("XDG_BIN_HOME")
    if xdg_bin:
        return Path(xdg_bin) / "gaia"
    return (home if home is not None else Path.home()) / ".local" / "bin" / "gaia"


def _is_gaia_shim(shim: Path, gaia_home: Path) -> bool:
    """Whether ``shim`` is the desktop app's wrapper around this home's venv."""
    try:
        if shim.is_symlink() or not shim.is_file() or shim.stat().st_size > 4096:
            return False
        match = _SHIM_RE.fullmatch(shim.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return False
    if match is None:
        return False
    target = Path(match.group(1)).resolve(strict=False)
    return target.is_relative_to((gaia_home / "venv").resolve(strict=False))


def _remove_shim(shim: Path, gaia_home: Path, printer: Callable[[str], None]) -> bool:
    # Re-check at delete time: the file may have changed since the plan.
    if not _is_gaia_shim(shim, gaia_home):
        _print(f"  [skip] {shim} (no longer GAIA's shim)", printer=printer)
        return True
    try:
        shim.unlink()
    except OSError as exc:
        _print(f"  [error] failed to remove {shim}: {exc}", printer=printer)
        return False
    _print(f"  [removed] {shim}", printer=printer)
    return True


CREDENTIAL_SERVICE = "gaia.connections"


def _credential_deleters() -> List[tuple]:
    """``(label, delete)`` for every GAIA credential slot outside MCP server config.

    MCP server secrets are left alone: ``mcp_servers.json`` survives the purge
    and still references them.
    """
    # pylint: disable=import-outside-toplevel
    # Registers the providers.
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.config import GaiaConfigError
    from gaia.connectors import accounts, store
    from gaia.connectors.registry import REGISTRY
    from gaia.llm import cloud_keys
    from gaia.llm.lemonade_choice import API_KEY_SECRET_NAME
    from gaia.messaging.slack import credentials as slack_credentials

    deleters: List[tuple] = []
    for spec in REGISTRY.all():
        if spec.type != "oauth_pkce":
            continue
        provider = spec.id
        deleters.append(
            (
                f"{provider} sign-ins",
                lambda p=provider: accounts.remove_all_accounts(p),
            )
        )
        deleters.append(
            (
                f"{provider} OAuth app credentials",
                lambda p=provider: store.clear_provider_credentials(p),
            )
        )
    try:
        providers = cloud_keys.known_providers()
    except GaiaConfigError as exc:
        providers = cloud_keys.PROVIDERS

        def _report(e: Exception = exc) -> None:
            raise e

        # Reported with the other failures; the built-in keys are still removed.
        deleters.append(("API keys of cloud providers you added", _report))
    for provider in providers:
        deleters.append(
            (f"{provider} API key", lambda p=provider: cloud_keys.forget_key(p))
        )
    deleters.append(
        ("Lemonade API key", lambda: store.delete_secret(API_KEY_SECRET_NAME))
    )
    deleters.append(("Slack tokens", slack_credentials.clear))
    return deleters


def _clear_credentials(printer: Callable[[str], None] = print) -> bool:
    """Delete GAIA's entries in the OS credential store. False on any failure."""
    if importlib.util.find_spec("keyring") is None:
        _print(
            "  [skip] OS credential store (keyring is not installed, so GAIA "
            "saved nothing there)",
            printer=printer,
        )
        return True
    import keyring
    from keyring.backends import fail as no_store
    from keyring.backends import null as disabled_store

    from gaia.connectors.errors import ConnectorsError

    try:
        backend = keyring.get_keyring()
    except Exception as exc:  # noqa: BLE001 - reported, not swallowed
        _print(
            f"  [error] could not open the OS credential store: {exc}", printer=printer
        )
        return False
    # Headless Linux, WSL and containers: nothing could have been saved there.
    if isinstance(backend, (no_store.Keyring, disabled_store.Keyring)):
        _print(
            "  [skip] OS credential store (none is available here, so GAIA "
            "saved nothing there)",
            printer=printer,
        )
        return True

    try:
        deleters = _credential_deleters()
    except (ConnectorsError, ImportError) as exc:
        _print(
            f"  [error] could not open the OS credential store: {exc}",
            printer=printer,
        )
        return False

    failed = []
    for label, delete in deleters:
        try:
            delete()
        except Exception as exc:  # noqa: BLE001 - report each slot, keep going
            failed.append(f"{label}: {exc}")
    for failure in failed:
        _print(f"  [error] credential store: {failure}", printer=printer)
    if not failed:
        _print(
            f"  [removed] GAIA's sign-ins and API keys ({CREDENTIAL_SERVICE})",
            printer=printer,
        )
    return not failed


# ---------------------------------------------------------------------------
# Installer shell rc / user PATH edits
# ---------------------------------------------------------------------------

# Exactly what installer/scripts/install.sh appends: "", this marker, the export.
RC_MARKER = "# Added by GAIA installer"
_RC_EXPORT_PREFIX = 'export PATH="$PATH:'
# Every file install.sh may write its block to (primary rc + .bashrc + .zshrc).
_RC_FILES = (".zshrc", ".bashrc", ".bash_profile", ".profile")


def _installer_posix_path_dirs(home: Optional[Path] = None) -> set:
    gaia = default_gaia_home(home)
    return {str(gaia / "venv" / "bin"), str(gaia / "bin")}


def _is_installer_export(line: str, allowed_dirs: set) -> bool:
    """Current (bin only), 0.23+ (venv/bin + bin) and pre-0.23 (venv/bin only) shapes."""
    if not (line.startswith(_RC_EXPORT_PREFIX) and line.endswith('"')):
        return False
    dirs = line[len(_RC_EXPORT_PREFIX) : -1].split(":")
    return bool(dirs) and all(d in allowed_dirs for d in dirs)


def _strip_installer_rc_blocks(text: str, allowed_dirs: set) -> tuple:
    """Remove every installer block from ``text``.

    Returns ``(new_text, removed, unrecognized)``: ``unrecognized`` counts
    marker lines whose export was hand-edited, which are left in place.
    """
    lines = text.splitlines(keepends=True)
    out: List[str] = []
    removed = unrecognized = 0
    i = 0
    while i < len(lines):
        if lines[i].rstrip("\r\n") == RC_MARKER:
            nxt = lines[i + 1].rstrip("\r\n") if i + 1 < len(lines) else ""
            if _is_installer_export(nxt, allowed_dirs):
                # The installer wrote the blank line before its marker too.
                if out and out[-1] in ("\n", "\r\n"):
                    out.pop()
                removed += 1
                i += 2
                continue
            unrecognized += 1
        out.append(lines[i])
        i += 1
    return "".join(out), removed, unrecognized


def _rc_edit_candidates(home: Optional[Path] = None) -> tuple:
    """Return ``(files_to_edit, hand_edited_files, unreadable_messages)``.

    An rc file that cannot be read is reported rather than raised: tidying up
    PATH is a side task, and failing it must not strand the user data the
    purge was asked to delete. The caller records the message and the run
    still exits non-zero — the same shape :func:`_edit_rc_file` already uses
    when the *write* fails.
    """
    user_home = home if home is not None else Path.home()
    allowed = _installer_posix_path_dirs(home)
    to_edit: List[Path] = []
    hand_edited: List[Path] = []
    unreadable: List[str] = []
    for name in _RC_FILES:
        rc = user_home / name
        if not rc.is_file():
            continue
        try:
            text = rc.read_bytes().decode("utf-8", errors="surrogateescape")
        except OSError as exc:
            unreadable.append(
                f"could not read {rc} to check for the GAIA installer's PATH "
                f"line: {exc}. Fix its permissions or remove the "
                f"'{RC_MARKER}' block by hand."
            )
            continue
        _, removed, unrecognized = _strip_installer_rc_blocks(text, allowed)
        if removed:
            to_edit.append(rc)
        if unrecognized:
            hand_edited.append(rc)
    return to_edit, hand_edited, unreadable


def _edit_rc_file(
    rc: Path, allowed_dirs: set, *, printer: Callable[[str], None] = print
) -> bool:
    """Rewrite ``rc`` without the installer blocks. Follows symlinks."""
    tmp: Optional[Path] = None
    try:
        target = rc.resolve(strict=True)
        text = target.read_bytes().decode("utf-8", errors="surrogateescape")
        new_text, removed, _ = _strip_installer_rc_blocks(text, allowed_dirs)
        if not removed:
            _print(f"  [skip] {rc} (no GAIA installer PATH line)", printer=printer)
            return True
        tmp = target.with_name(f".{target.name}.gaia-uninstall.tmp")
        tmp.write_bytes(new_text.encode("utf-8", errors="surrogateescape"))
        shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except OSError as exc:
        _print(f"  [error] failed to edit {rc}: {exc}", printer=printer)
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        return False
    _print(f"  [edited] {rc} (removed the GAIA installer PATH line)", printer=printer)
    return True


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _installer_windows_path_dirs(user_home) -> List[str]:
    """What installer/scripts/install.ps1 adds to the user PATH."""
    gaia = ntpath.normpath(default_gaia_home(Path(user_home)))
    return [ntpath.join(gaia, "venv", "Scripts"), ntpath.join(gaia, "bin")]


def _normalize_path_entry(entry: str) -> str:
    return entry.strip().strip('"').replace("/", "\\").rstrip("\\").casefold()


def _strip_user_path_entries(raw: str, targets: List[str]) -> tuple:
    """Drop ``targets`` from a raw ``;``-separated PATH, keeping every other
    entry exactly as written (``%VARS%`` unexpanded). Returns
    ``(new_raw, removed_entries)``."""
    wanted = {_normalize_path_entry(t) for t in targets}
    kept: List[str] = []
    removed: List[str] = []
    for entry in raw.split(";"):
        if entry.strip() and _normalize_path_entry(entry) in wanted:
            removed.append(entry)
        else:
            kept.append(entry)
    return ";".join(kept), removed


def _read_user_path() -> tuple:
    """Return ``(raw_value, registry_kind)`` of ``HKCU\\Environment\\Path``.

    ``winreg`` returns REG_EXPAND_SZ unexpanded, so ``%VARS%`` survive a
    rewrite (the same rule installer/nsis/gaia-path.ps1 follows).
    """
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ
        ) as key:
            return winreg.QueryValueEx(key, "Path")
    except FileNotFoundError:
        return "", winreg.REG_EXPAND_SZ


def _write_user_path(value: str, kind: int) -> None:
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, "Path", 0, kind, value)


def _broadcast_environment_change() -> bool:
    """Tell Explorer the user environment changed. Returns False on failure."""
    import ctypes

    hwnd_broadcast, wm_settingchange, smto_abortifhung = 0xFFFF, 0x1A, 0x2
    result = ctypes.c_ulong(0)
    return bool(
        ctypes.windll.user32.SendMessageTimeoutW(
            hwnd_broadcast,
            wm_settingchange,
            0,
            "Environment",
            smto_abortifhung,
            5000,
            ctypes.byref(result),
        )
    )


def _windows_path_entries_to_remove(home: Optional[Path] = None) -> tuple:
    """Return ``(entries_to_remove, unreadable_messages)`` for the user PATH.

    A registry value that cannot be read is reported rather than raised, for
    the same reason as :func:`_rc_edit_candidates`.
    """
    user_home = home if home is not None else Path.home()
    try:
        raw, _ = _read_user_path()
    except OSError as exc:
        return [], [
            f"could not read the user PATH from HKCU\\Environment: {exc}. "
            "Remove the ~\\.gaia\\venv\\Scripts and ~\\.gaia\\bin entries by "
            "hand (Settings > System > About > Advanced system settings > "
            "Environment Variables)."
        ]
    _, removed = _strip_user_path_entries(raw, _installer_windows_path_dirs(user_home))
    return removed, []


def _remove_windows_path_entries(
    home: Optional[Path] = None, *, printer: Callable[[str], None] = print
) -> bool:
    user_home = home if home is not None else Path.home()
    try:
        raw, kind = _read_user_path()
        new_raw, removed = _strip_user_path_entries(
            raw, _installer_windows_path_dirs(user_home)
        )
        if not removed:
            _print("  [skip] user PATH (no GAIA installer entries)", printer=printer)
            return True
        _write_user_path(new_raw, kind)
    except OSError as exc:
        _print(f"  [error] failed to update the user PATH: {exc}", printer=printer)
        return False
    for entry in removed:
        _print(f"  [removed] user PATH entry {entry}", printer=printer)
    if not _broadcast_environment_change():
        _print(
            "  [note] could not notify Windows of the PATH change; sign out and "
            "back in before opening a new terminal.",
            printer=printer,
        )
    return True


def _safe_roots(home: Optional[Path] = None) -> List[Path]:
    """Return the set of directories that ``_remove_path`` is allowed to
    delete into.

    Containment guard: any path ``_remove_path`` touches must resolve to a
    location inside one of these roots. Defence-in-depth against future
    regressions that could otherwise escalate to arbitrary deletion.

    NOTE: the first root is the GAIA home itself, so this guard is only
    meaningful once :func:`_assert_purgeable_home` has established that the
    GAIA home is not the user's home directory or a drive root.
    """
    return [
        _gaia_home(home),
        _lemonade_models_dir(home),
        _huggingface_cache_dir(home),
        *(
            folder / item
            for folder in _desktop_app_data_dirs(home)
            for item in _DESKTOP_BROWSER_DATA
        ),
    ]


# ---------------------------------------------------------------------------
# GAIA home safety
# ---------------------------------------------------------------------------


# ``UnsafeGaiaHomeError`` now lives in gaia.config (imported above) and stays
# importable from here, where it was first defined. The structural predicate
# lives beside it so the Agent UI, which owns the same <GAIA_HOME>/documents
# tree, cannot drift from this command's idea of unsafe.


# Entries only GAIA creates. At least one must exist before any tier deletes
# anything, so pointing GAIA_HOME at an arbitrary directory (a project checkout
# whose ``venv/`` we would eat, say) is refused instead of emptied.
# ``venv`` is deliberately NOT a marker — it is the one deletion target that
# routinely exists in directories we do not own, and both installers create
# theirs at a hardcoded ``~/.gaia/venv`` regardless of GAIA_HOME. ``.gaia``-named
# directories are accepted on name alone: that is the default location and it is
# always ours, marker or not.
GAIA_HOME_MARKERS = (
    "config.json",
    "gaia.log",
    "logs",
    "chat",
    "memory.db",
    "scratchpad.db",
    "connectors",
    "lemonade",
    "electron-config.json",
    "electron-install-state.json",
    "electron-install.log",
)


def _shared_config_dirs(user_home: Path) -> List[Path]:
    """Folders every program keeps its settings in, so never GAIA's to purge."""
    dirs = [
        user_home / ".config",
        user_home / ".local" / "share",
        user_home / "Library" / "Application Support",
        user_home / "AppData" / "Roaming",
        user_home / "AppData" / "Local",
    ]
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA"):
        raw = os.environ.get(var)
        if raw:
            dirs.append(Path(raw))
    return [d.resolve(strict=False) for d in dirs]


def _assert_purgeable_home(
    home: Optional[Path] = None, *, tier: str = "--purge"
) -> Path:
    """Return the resolved GAIA home, or raise if deleting into it is unsafe.

    Two independent guards, because ``_safe_roots`` lists the GAIA home as
    an allowed root and is therefore vacuous when that home is wrong:

    1. **Structural** — the GAIA home may not be a filesystem/drive root, the
       user's home directory, or any ancestor of it. ``GAIA_HOME=$HOME`` turns
       the Tier-3 list into ``$HOME/venv`` + ``$HOME/documents``, and
       ``documents`` resolves case-insensitively onto the real ``Documents``
       on Windows and APFS. Nor may it be a folder every program shares, such
       as ``~/.config``, which ``GAIA_CONFIG_DIR`` can name.
    2. **Identity** — the directory must look like GAIA's, not like somebody's
       data folder. Both tiers are checked: ``--venv`` deletes
       ``$GAIA_HOME/venv``, so guarding only ``--purge`` would still eat a
       project checkout's virtualenv.

    ``tier`` names the flag in the error so the message matches what the user
    actually ran.

    Raises:
        UnsafeGaiaHomeError: with an actionable message naming the variable.
    """
    gaia_home = _gaia_home(home)
    resolved = gaia_home.resolve(strict=False)
    user_home = (home if home is not None else Path.home()).resolve(strict=False)

    variable = _home_variable()
    hint = (
        f"{variable} is set to {os.environ[variable]!r}."
        if variable
        else "GAIA_HOME is not set, so this came from Path.home()."
    )

    reason = unsafe_gaia_home_reason(resolved, user_home)

    if reason == GAIA_HOME_IS_FS_ROOT:
        raise UnsafeGaiaHomeError(
            f"Refusing to uninstall: the GAIA home resolves to the filesystem "
            f"root {resolved}. {hint} Point {variable or 'GAIA_HOME'} at a dedicated GAIA data "
            f"directory (the default is {default_gaia_home(user_home)})."
        )

    if reason == GAIA_HOME_HOLDS_USER_HOME:
        raise UnsafeGaiaHomeError(
            f"Refusing to uninstall: the GAIA home resolves to {resolved}, "
            f"which is your home directory (or contains it). Purging it would "
            f"delete {resolved / 'documents'} — on Windows and macOS that is "
            f"your real Documents folder. {hint} Point {variable or 'GAIA_HOME'} at a dedicated "
            f"GAIA data directory (the default is {default_gaia_home(user_home)})."
        )

    if resolved in _shared_config_dirs(user_home):
        raise UnsafeGaiaHomeError(
            f"Refusing to uninstall: {resolved} is a folder other programs keep "
            f"their settings in too. {hint} Delete GAIA's own files in it by hand."
        )

    # A home that isn't there yet has nothing to delete, so an identity check on
    # it would only produce a scary error for a harmless no-op.
    if resolved.is_dir() and not _has_gaia_marker(resolved):
        raise UnsafeGaiaHomeError(
            f"Refusing to {tier} {resolved}: it does not look like a GAIA data "
            f"directory. Expected the directory to be named '.gaia' or to "
            f"contain one of: {', '.join(GAIA_HOME_MARKERS)}. {hint}"
        )

    return resolved


def _has_gaia_marker(resolved_home: Path) -> bool:
    """Whether ``resolved_home`` carries proof that GAIA owns it."""
    if resolved_home.name == ".gaia":
        return True
    for marker in GAIA_HOME_MARKERS:
        try:
            if (resolved_home / marker).exists():
                return True
        except OSError:
            continue
    return False


# ---------------------------------------------------------------------------
# Plan construction
# ---------------------------------------------------------------------------


@dataclass
class UninstallPlan:
    """What an invocation of ``gaia uninstall`` intends to do.

    ``tiered_paths`` is a list of ``(tier_label, path)`` tuples so dry-run
    output can show *why* a path was selected.
    """

    tiered_paths: List[tuple] = field(default_factory=list)
    purge_lemonade: bool = False
    purge_models_path: Optional[Path] = None
    purge_hf_cache_path: Optional[Path] = None
    model_notice: str = ""
    # Stop the daemon before deleting its state, or it rewrites instance.json.
    stop_daemon: bool = False
    clear_credentials: bool = False
    shim_path: Optional[Path] = None
    rc_files: List[Path] = field(default_factory=list)
    windows_path_entries: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    # PATH edits that could not even be inspected. Reported, and the run exits
    # non-zero — but they must not block the deletions the user asked for.
    blocked_edits: List[str] = field(default_factory=list)

    def unique_paths(self) -> List[Path]:
        """Return deduplicated paths preserving the order they were added."""
        seen = set()
        out: List[Path] = []
        for _, path in self.tiered_paths:
            if path in seen:
                continue
            seen.add(path)
            out.append(path)
        return out

    def is_empty(self) -> bool:
        return (
            not self.tiered_paths
            and not self.purge_lemonade
            and self.purge_models_path is None
            and self.purge_hf_cache_path is None
            and not self.rc_files
            and not self.windows_path_entries
            and not self.clear_credentials
            and self.shim_path is None
        )


class _ModelCleanupBlocked(RuntimeError):
    """Stop before deleting the settings needed to manage shared downloads."""


def _configured_models_folder(home: Optional[Path]) -> Optional[Path]:
    """Read the choice before purge, without writing a lock file during preview."""
    config_dir = env_path(os.environ.get("GAIA_CONFIG_DIR")) or _gaia_home(home)
    config = env_path(os.environ.get("GAIA_CONFIG_FILE")) or config_dir / "config.json"

    # A choice tells us where to look. It never grants permission to delete.
    try:
        doc = json.loads(config.read_text(encoding="utf-8"))
    except FileNotFoundError:
        doc = {}
    except OSError as exc:
        raise _ModelCleanupBlocked(
            f"Cannot read the model settings in {config}. {exc}. "
            "Check the file permissions before trying again."
        ) from exc
    except ValueError as exc:
        raise _ModelCleanupBlocked(str(DamagedConfigError(config, str(exc)))) from exc
    if not isinstance(doc, dict):
        raise _ModelCleanupBlocked(
            str(DamagedConfigError(config, "expected a JSON object"))
        )
    chosen = doc.get("lemonade_models_dir")
    if chosen is not None and not isinstance(chosen, str):
        raise _ModelCleanupBlocked(
            f"Set lemonade_models_dir in {config} to a folder path or null."
        )
    return Path(chosen) if chosen else None


# What Hugging Face libraries create at the top of a hub cache, plus the files
# Windows and macOS drop in any folder.
_HUB_REPO = re.compile(r"(?:models|datasets|spaces|kernels)--.+")
_HUB_FILE = re.compile(
    r"version(?:_\w+)?\.txt|CACHEDIR\.TAG|tmp\w{8}"
    r"|\.DS_Store|desktop\.ini|Thumbs\.db",
    re.IGNORECASE,
)


def _assert_purgeable_hub(home: Optional[Path]) -> None:
    """Refuse to delete a folder ``HF_HUB_CACHE`` or ``HF_HOME`` names by mistake.

    A ``models--*`` folder is not proof on its own: Hugging Face creates one
    wherever the variable points, a documents folder included. So anything it
    did not create there stops the purge.

    Raises:
        _ModelCleanupBlocked: with a message naming the variable to fix.
    """
    variable = next(
        (name for name in ("HF_HUB_CACHE", "HF_HOME") if os.environ.get(name)), None
    )
    if variable is None:
        return
    hub = _huggingface_cache_dir(home)
    user_home = home if home is not None else Path.home()
    hint = (
        f"{variable} is set to {os.environ[variable]!r}. Point {variable} at your "
        "Hugging Face cache, or rerun without --purge-hf-cache."
    )
    try:
        resolved = hub.resolve(strict=False)
        user_home = user_home.resolve(strict=False)
        reason = unsafe_gaia_home_reason(resolved, user_home)
        if reason == GAIA_HOME_IS_FS_ROOT:
            raise _ModelCleanupBlocked(
                f"Refusing to delete {resolved}: it is the root of a drive. {hint}"
            )
        if reason == GAIA_HOME_HOLDS_USER_HOME:
            raise _ModelCleanupBlocked(
                f"Refusing to delete {resolved}: it is your home directory, or "
                f"contains it. {hint}"
            )
        if resolved == user_home / ".cache" / "huggingface" / "hub":
            return
        with os.scandir(hub) as entries:
            foreign = sorted(
                entry.name
                for entry in entries
                if not (
                    (entry.name == ".locks" or _HUB_REPO.fullmatch(entry.name))
                    if entry.is_dir()
                    else _HUB_FILE.fullmatch(entry.name)
                )
            )
    except FileNotFoundError:
        return
    except OSError as exc:
        raise _ModelCleanupBlocked(
            f"Cannot inspect {hub}. {exc.strerror or exc}. {hint}"
        ) from exc
    if foreign:
        shown = ", ".join(foreign[:3])
        if len(foreign) > 3:
            shown += f" and {len(foreign) - 3} more"
        raise _ModelCleanupBlocked(
            f"Refusing to delete {hub}: it holds files that are not part of a "
            f"Hugging Face cache ({shown}). {hint} If this is your cache, move "
            "those files out first."
        )


def _has_entries(folder: Path) -> bool:
    """Even non-model files matter when checking for overlapping paths."""
    try:
        with os.scandir(folder) as entries:
            return next(entries, None) is not None
    except FileNotFoundError:
        return False


def _has_downloads(
    folder: Path, *, scope: Literal["models", "legacy", "hub"] = "models"
) -> bool:
    """Find models, or also dataset and Space downloads for a whole-hub purge."""
    if not _has_entries(folder):
        return False
    weights = (
        ".gguf",
        ".safetensors",
        ".onnx",
        ".onnx.data",
        ".bin",
        ".pt",
        ".pth",
        ".ckpt",
    )
    # Lemonade used ordinary subfolders. A shared hub uses repository prefixes.
    # Only an explicit whole-hub purge includes non-model repositories.
    pending = [(folder, False)]
    while pending:
        current, other_repo = pending.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                name = entry.name.lower()
                if entry.is_file():
                    if (
                        other_repo
                        and not name.startswith(".")
                        and not name.endswith(".lock")
                    ):
                        return True
                    if name.removesuffix(".partial").endswith(weights):
                        return True
                    # The hub stores large downloads by digest, without an extension.
                    if current.name == "blobs" and re.fullmatch(
                        r"[0-9a-f]{64}(?:\.incomplete)?", name
                    ):
                        return True
                    continue
                if name.startswith(".") or name == "refs":
                    continue
                child_other = other_repo
                if current == folder and scope != "legacy":
                    child_other = scope == "hub" and name.startswith(
                        ("datasets--", "spaces--")
                    )
                    if not child_other and not name.startswith("models--"):
                        continue
                if entry.is_dir(follow_symlinks=False) and not _is_link(
                    Path(entry.path)
                ):
                    pending.append((Path(entry.path), child_other))
    return False


def _plan_model_cleanup(plan: UninstallPlan, home: Optional[Path]) -> None:
    """Protect shared downloads on every purge and explain the selected caches."""
    legacy = plan.purge_models_path
    hub = _huggingface_cache_dir(home)
    chosen = _configured_models_folder(home)
    selected = {}
    if legacy is not None:
        selected[legacy] = f"the legacy Lemonade cache ({legacy})"
    if plan.purge_hf_cache_path is not None:
        selected[hub] = f"the Hugging Face hub cache ({hub})"
    kept = []
    try:
        for path in selected:
            if _is_link(path):
                raise _ModelCleanupBlocked(
                    f"The model folder {path} is a link. Check its target first."
                )
        found = (legacy is not None and _has_downloads(legacy, scope="legacy")) or (
            plan.purge_hf_cache_path is not None and _has_downloads(hub, scope="hub")
        )
        # A hub-only request can leave older Lemonade downloads untouched.
        folders = [hub, chosen]
        retained_legacy = None
        if plan.purge_hf_cache_path is not None and legacy is None:
            retained_legacy = _lemonade_models_dir(home)
            folders.append(retained_legacy)
        # Even files that are not models matter if a purge overlaps the folder.
        for folder in dict.fromkeys(folders):
            if folder is None or not _has_entries(folder):
                continue
            target = folder.resolve()
            if plan.purge_hf_cache_path is not None and target.is_relative_to(
                hub.resolve()
            ):
                continue
            for path in (*selected, *plan.unique_paths()):
                if not _exists(path) or _is_link(path):
                    continue
                deleting = path.resolve()
                if target.is_relative_to(deleting) or deleting.is_relative_to(target):
                    raise _ModelCleanupBlocked(
                        f"Shared model folder {folder} overlaps {path}. "
                        "Move the models you want to keep before uninstalling."
                    )
            if selected and _has_downloads(
                folder, scope="legacy" if folder == retained_legacy else "models"
            ):
                kept.append(str(folder))
    except (OSError, ValueError) as exc:
        location = getattr(exc, "filename", None) or "the model folders"
        reason = getattr(exc, "strerror", None) or str(exc)
        raise _ModelCleanupBlocked(
            f"Cannot inspect {location}. {reason}. Check paths and permissions."
        ) from exc

    if not selected:
        return
    if kept:
        plan.model_notice = (
            "Other apps can use these folders. GAIA keeps " + ", ".join(kept) + "."
        )
        remedy = (
            "To remove individual downloads before uninstalling, open Settings "
            "> Models > Model provider > Manage downloads and disk space."
        )
        if not found:
            raise _ModelCleanupBlocked(
                f"No downloads in {' or '.join(selected.values())}. "
                f"{plan.model_notice} {remedy} "
                "To keep them, rerun without --purge-models or --purge-hf-cache."
            )
        plan.notes.append(remedy)
    elif not found:
        plan.model_notice = "No downloaded models found in the selected caches."


def build_plan(
    *,
    venv: bool,
    purge: bool,
    purge_lemonade: bool,
    purge_models: bool,
    purge_hf_cache: bool = False,
    home: Optional[Path] = None,
) -> UninstallPlan:
    """Build an :class:`UninstallPlan` from the parsed flag set.

    Assumes validation has already happened (``--purge-lemonade`` /
    ``--purge-models`` / ``--purge-hf-cache`` must come with ``--purge``).
    ``--purge`` wins over ``--venv`` if both are passed.

    Raises:
        _ModelCleanupBlocked: when model cleanup would miss all shared
            downloads or could remove data the user expects to keep, or the
            Hugging Face folder to delete is not a Hugging Face cache.
        UnsafeGaiaHomeError: when a tier would delete inside a GAIA home that
            is really the user's home directory, a drive root, or a directory
            with no sign that GAIA owns it.
    """
    plan = UninstallPlan()

    if purge or venv:
        _assert_purgeable_home(home, tier="--purge" if purge else "--venv")

    if purge:
        for path in _purge_paths(home):
            plan.tiered_paths.append(("--purge", path))
        # The credential store is per-user, not per-home: it also serves ~/.gaia.
        plan.clear_credentials = _purges_installer_home(home)
        if not plan.clear_credentials:
            plan.notes.append(
                f"GAIA's saved sign-ins and API keys ({CREDENTIAL_SERVICE}) are "
                f"shared with {default_gaia_home(home)}, so a purge of another "
                "GAIA home leaves them alone."
            )
            default_home = default_gaia_home(home)
            if default_home.is_dir():
                plan.notes.append(
                    f"GAIA may also keep data in {default_home}: some parts of it, "
                    f"such as the terminal app's chats, ignore {_home_variable()}. "
                    "To purge that folder too, unset the variable and run this again."
                )
        _plan_installer_leftovers(plan, home)
        _plan_desktop_shim(plan, home)
        if plan.clear_credentials:
            for path in _desktop_browser_data(home):
                plan.tiered_paths.append(("--purge", path))
    elif venv:
        for path in _venv_paths(home):
            plan.tiered_paths.append(("--venv", path))

    if purge_lemonade:
        plan.purge_lemonade = True

    if purge_hf_cache:
        _assert_purgeable_hub(home)
        plan.purge_hf_cache_path = _huggingface_cache_dir(home)

    if purge_models:
        plan.purge_models_path = _lemonade_models_dir(home)

    if purge:
        _plan_model_cleanup(plan, home)

    return plan


def _plan_installer_leftovers(plan: UninstallPlan, home: Optional[Path]) -> None:
    """Add daemon state and the one-line installer's PATH edits to a purge."""
    gaia_home = _gaia_home(home).resolve(strict=False)
    host = _daemon_host_dir()
    try:
        host_inside = host.resolve(strict=False).is_relative_to(gaia_home)
    except OSError:
        host_inside = False
    if host_inside:
        plan.tiered_paths.append(("--purge", host))
        # Only here: a daemon this purge does not stop still holds its lock.
        plan.tiered_paths.append(("--purge", _gaia_home(home) / "daemon.lock"))
        plan.stop_daemon = True
    elif host.exists():
        # Name a variable only when one is actually set: a symlinked host/ lands
        # here with neither exported.
        set_vars = [
            v for v in ("GAIA_DAEMON_HOME", _home_variable()) if v and os.environ.get(v)
        ]
        cause = f" ({set_vars[0]})" if set_vars else ""
        plan.notes.append(
            f"Daemon state at {host} is outside the GAIA home{cause}, "
            "so it is left alone. Run `gaia daemon stop`, then delete it yourself."
        )

    if not _purges_installer_home(home):
        return
    plan.rc_files, hand_edited, unreadable = _rc_edit_candidates(home)
    plan.blocked_edits.extend(unreadable)
    for rc in hand_edited:
        plan.notes.append(
            f"{rc} has a '{RC_MARKER}' line whose PATH export was changed by "
            "hand, so it is left alone. Remove it by hand if you no longer need it."
        )
    if _is_windows():
        plan.windows_path_entries, unreadable = _windows_path_entries_to_remove(home)
        plan.blocked_edits.extend(unreadable)


def _plan_desktop_shim(plan: UninstallPlan, home: Optional[Path]) -> None:
    """Add the desktop app's ``gaia`` shim when it wraps this home's venv."""
    if _is_windows():
        return
    shim = _desktop_shim_path(home)
    if not os.path.lexists(shim):
        return
    if _is_gaia_shim(shim, _gaia_home(home)):
        plan.shim_path = shim
    else:
        plan.notes.append(
            f"{shim} is not the desktop app's shim for this GAIA home, so it is "
            "left alone."
        )


def _exists(path: Path) -> bool:
    """``lexists``, but an unreadable entry counts as present so it is shown."""
    try:
        return os.path.lexists(path)
    except OSError:
        return True


def _kept_entries(plan: UninstallPlan, gaia_home: Path) -> List[Path]:
    """Entries in the GAIA home that the plan leaves in place."""
    planned = {
        path.name
        for path in plan.unique_paths()
        if path.parent.resolve(strict=False) == gaia_home
    }
    try:
        children = sorted(gaia_home.iterdir())
    except OSError:
        return []
    return [child for child in children if child.name not in planned]


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------


def _print(msg: str = "", *, printer: Callable[[str], None] = print) -> None:
    printer(msg)


def _print_no_flags_help(printer: Callable[[str], None] = print) -> None:
    """Friendly message shown when ``gaia uninstall`` runs with no flags."""
    lines = [
        "",
        "gaia uninstall — tiered cleanup of the GAIA Python install.",
        "",
        "This command intentionally does nothing without a flag. The Electron",
        "app uninstaller removes the app binaries and shortcuts (Tier 1); this",
        "CLI only owns the shared Python state under ~/.gaia/ and the",
        "Lemonade cache.",
        "",
        "Choose a tier:",
        "  gaia uninstall --venv            Remove ~/.gaia/venv/ (Tier 2)",
        "  gaia uninstall --purge           Remove venv + chats + documents +",
        "                                   memory + sessions + transcripts +",
        "                                   screenshots + undo snapshots +",
        "                                   config + agents + caches + embedded",
        "                                   Lemonade + logs + installer binaries +",
        "                                   daemon state + saved sign-ins and API",
        "                                   keys, and the installer's PATH edits",
        "                                   (Tier 3)",
        "",
        "Optional extras (must be combined with --purge):",
        "  --purge-lemonade                 Also uninstall a system-wide Lemonade Server",
        "  --purge-models                   Remove only the legacy Lemonade model cache",
        "  --purge-hf-cache                 Remove the entire shared Hugging Face hub cache",
        "",
        "Safety:",
        "  --dry-run                        Show what would be removed, touch nothing",
        "  --yes, -y                        Skip the confirmation prompt",
        "",
        "Tip: run `gaia uninstall --dry-run --purge` first to preview everything.",
        "",
    ]
    for line in lines:
        _print(line, printer=printer)


def _print_plan(
    plan: UninstallPlan,
    *,
    dry_run: bool,
    gaia_home: Optional[Path] = None,
    printer: Callable[[str], None] = print,
) -> None:
    # Show the resolved root before the paths: GAIA_HOME can move it, and the
    # user must be able to see where the deletion will actually land.
    if gaia_home is not None:
        _print(f"GAIA home: {gaia_home}", printer=printer)
    header = "[dry-run] Would remove:" if dry_run else "The following will be removed:"
    _print(header, printer=printer)
    for label, path in plan.tiered_paths:
        if _exists(path):
            _print(f"  ({label}) {path}", printer=printer)
    if plan.clear_credentials:
        _print(
            f"  (--purge) GAIA's sign-ins and API keys in the OS credential store "
            f"({CREDENTIAL_SERVICE})",
            printer=printer,
        )
    if plan.shim_path is not None:
        _print(f"  (--purge) {plan.shim_path}", printer=printer)
    if plan.purge_lemonade:
        _print("  (--purge-lemonade) Lemonade Server (best-effort)", printer=printer)
    if plan.purge_models_path is not None and _exists(plan.purge_models_path):
        _print(
            f"  (--purge-models) {plan.purge_models_path}",
            printer=printer,
        )
    if plan.purge_hf_cache_path is not None and _exists(plan.purge_hf_cache_path):
        _print(
            f"  (--purge-hf-cache) {plan.purge_hf_cache_path}",
            printer=printer,
        )
    for rc in plan.rc_files:
        _print(
            f"  (--purge) {rc}: the '{RC_MARKER}' PATH line",
            printer=printer,
        )
    for entry in plan.windows_path_entries:
        _print(f"  (--purge) user PATH entry {entry}", printer=printer)
    if plan.model_notice:
        _print(f"  [note] {plan.model_notice}", printer=printer)
    for note in plan.notes:
        _print(f"  [note] {note}", printer=printer)
    purging = any(label == "--purge" for label, _ in plan.tiered_paths)
    if purging and gaia_home is not None:
        kept = _kept_entries(plan, gaia_home)
        if kept:
            _print(
                "Kept (connector setup, your own skills and files, other tools' files):",
                printer=printer,
            )
            for path in kept:
                _print(f"  {path}", printer=printer)
    _print(printer=printer)


# ---------------------------------------------------------------------------
# Confirmation
# ---------------------------------------------------------------------------


def _should_skip_prompt(yes: bool) -> bool:
    """Return True if we should not show an interactive prompt.

    Explicit ``--yes`` always skips. Non-TTY stdin also skips so that silent
    uninstallers (NSIS, Debian ``postrm``, CI) work without the flag.

    NOTE: This applies to Tier 2 (``--venv``) only. ``--purge`` adds an
    extra guardrail in :func:`run` that refuses to proceed on non-TTY stdin
    without an explicit ``--yes`` (the inline guard before ``build_plan``).
    """
    if yes:
        return True
    return not stdin_is_tty()


def _stdin_is_tty() -> bool:
    """Return True if stdin looks like an interactive terminal.

    Delegates to the shared predicate in ``gaia.installer._stdin`` so
    uninstall and init share exactly one implementation.
    """
    return stdin_is_tty()


def _confirm(
    prompt: str = "Continue? [y/N]: ",
    *,
    input_fn: Callable[[str], str] = input,
) -> bool:
    try:
        answer = input_fn(prompt)
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


# ---------------------------------------------------------------------------
# Log handler cleanup (Windows data-loss guard)
# ---------------------------------------------------------------------------


def _close_gaia_log_handlers(home: Optional[Path] = None) -> None:
    """Detach + close any :class:`logging.FileHandler` whose target file
    lives inside the GAIA home directory.

    Required before a Tier 3 purge on Windows: ``gaia/gaia.log`` is opened
    by :mod:`gaia.logger` with an exclusive file handle, and leaving it
    open causes ``shutil.rmtree`` to raise ``PermissionError`` mid-delete,
    resulting in a partial-state uninstall. Closing the handler(s) up
    front makes the log file freely deletable across all platforms.

    This is a no-op on POSIX / macOS (where unlinking an open file is
    allowed) but harmless and kept unconditional for simplicity.
    """
    try:
        gaia_root = _gaia_home(home).resolve()
    except OSError:
        return

    # The GaiaLogger in gaia.logger attaches its FileHandler to the root
    # logger, but also inspect the "gaia" namespace handler list in case
    # future code attaches there directly.
    candidate_loggers = [logging.getLogger(), logging.getLogger("gaia")]

    for logger in candidate_loggers:
        for handler in list(logger.handlers):
            if not isinstance(handler, logging.FileHandler):
                continue
            base_name = getattr(handler, "baseFilename", None)
            if not base_name:
                continue
            try:
                handler_path = Path(base_name).resolve()
            except OSError:
                continue
            try:
                inside = handler_path.is_relative_to(gaia_root)
            except ValueError:
                inside = False
            if not inside:
                continue
            try:
                handler.close()
            except Exception:
                # Best-effort — never propagate a handler teardown error.
                pass
            try:
                logger.removeHandler(handler)
            except ValueError:
                pass


def _refuse_running_embedded_purge(
    home: Optional[Path],
    *,
    printer: Callable[[str], None] = print,
) -> bool:
    """Refuse a purge while the embedded Lemonade daemon still owns its tree.

    The purge path removes the entire ``lemonade`` directory, so it must use
    the same health check and unresponsive-process detection as the dedicated
    embedded uninstall command. The import stays lazy because the installer
    command is also used by platform uninstallers that do not need Lemonade.

    Returns:
        True when a live or unresponsive instance blocks the purge.
    """
    from gaia.llm.lemonade_embedded import EmbeddedLemonade

    status = EmbeddedLemonade(home=_gaia_home(home)).status()
    if not (status.running or status.unresponsive_pid):
        return False

    _print(
        "error: Cannot purge embedded Lemonade while it is running. "
        "Run `gaia lemonade embedded stop` first.",
        printer=printer,
    )
    return True


def _stop_daemon(printer: Callable[[str], None] = print) -> bool:
    """Stop a running GAIA daemon before its state directory is deleted.

    Mirrors ``gaia daemon stop``: graceful authed shutdown, then terminate.
    Returns False (and says why) when the daemon may still be running.
    """
    from gaia.daemon import client, instance, paths
    from gaia.daemon.errors import DaemonError

    inst = instance.read_instance()
    if inst is None:
        return _stop_orphaned_sidecars(printer)
    try:
        if not instance.pid_alive(inst.pid):
            return _stop_orphaned_sidecars(printer)
        try:
            client.request_shutdown(inst)
        except DaemonError:
            instance.terminate_instance(inst)
        if not client.wait_until_gone(inst, timeout=10.0):
            instance.terminate_instance(inst)
            if instance.pid_alive(inst.pid):
                _print(
                    f"error: The GAIA daemon (pid {inst.pid}) did not exit. "
                    "Run `gaia daemon stop` (or end that process), then re-run.",
                    printer=printer,
                )
                return False
    except ImportError as exc:
        _print(
            f"error: Cannot tell whether the GAIA daemon recorded in "
            f"{paths.instance_path()} (pid {inst.pid}) is still running: "
            f'{exc}. Install the daemon extras (`pip install "amd-gaia[api]"`), '
            f"or end pid {inst.pid} yourself, then re-run.",
            printer=printer,
        )
        return False
    _print(f"  [daemon] stopped the GAIA daemon (pid {inst.pid})", printer=printer)
    return _stop_orphaned_sidecars(printer)


def _stop_orphaned_sidecars(printer: Callable[[str], None] = print) -> bool:
    """Stop the agents a dead daemon left running. False when one survives."""
    from gaia.daemon.sidecars import ledger

    killed, survivors = ledger.reap_after_stop()
    for pid in killed:
        if pid not in survivors:
            _print(
                f"  [daemon] stopped an agent the daemon left running (pid {pid})",
                printer=printer,
            )
    if survivors:
        pids = ", ".join(str(pid) for pid in survivors)
        _print(
            f"error: GAIA agent process(es) {pids} are still running. End them "
            "(Task Manager on Windows, `kill -9` elsewhere), then re-run.",
            printer=printer,
        )
        return False
    return True


# ---------------------------------------------------------------------------
# Removal primitives
# ---------------------------------------------------------------------------


def _is_link(path: Path) -> bool:
    """Whether ``path`` is a symlink or a Windows junction.

    ``Path.is_symlink()`` is False for a junction, and a junction is the only
    way to relocate a directory on Windows without Developer Mode.
    """
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)  # 3.12+
    if isjunction is not None:
        return bool(isjunction(path))
    if not sys.platform.startswith("win"):
        # Junctions are a Windows concept; is_symlink() is the whole story.
        return False
    mount_point_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    if mount_point_tag is None:
        return False
    try:
        return getattr(path.lstat(), "st_reparse_tag", None) == mount_point_tag
    except OSError:
        return False


def _unlink_link(path: Path) -> None:
    """Delete a symlink / Windows junction itself, leaving its target alone."""
    try:
        path.unlink()
    except OSError as unlink_error:
        # A directory symlink or junction is a directory entry, so unlink()
        # refuses it on Windows; rmdir removes the link without recursing.
        try:
            os.rmdir(path)
        except OSError as rmdir_error:
            raise rmdir_error from unlink_error


def _remove_path(
    path: Path,
    *,
    allowed_roots: List[Path],
    printer: Callable[[str], None] = print,
) -> bool:
    """Remove ``path`` if it exists. Returns True on success or no-op.

    ``allowed_roots`` is a list of resolved absolute directories that
    ``path`` must fall inside once resolved. Any attempt to delete outside
    of those roots raises :class:`RuntimeError`, so a bug or regression
    elsewhere in the command cannot escalate into arbitrary filesystem
    deletion.

    Any :class:`OSError` (including ``PermissionError``) is caught and
    reported; the caller decides whether to escalate to an error exit code.
    """
    # Containment guard: resolve the candidate path and confirm it lives
    # inside at least one permitted root. We compare resolved paths on both
    # sides so relative segments can't sneak out.
    try:
        is_link = _is_link(path)
    except OSError as exc:
        _print(f"  [error] could not stat {path}: {exc}", printer=printer)
        return False

    try:
        if is_link:
            # A link is deleted AS a link, never followed, so containment is
            # checked on where the link lives — not where it points. Resolving
            # the target here would refuse a relocated ~/.gaia/documents.
            resolved = path.parent.resolve(strict=False) / path.name
        else:
            resolved = path.resolve(strict=False)
    except OSError as exc:
        _print(f"  [error] could not resolve {path}: {exc}", printer=printer)
        return False

    resolved_roots: List[Path] = []
    for root in allowed_roots:
        try:
            resolved_roots.append(root.resolve(strict=False))
        except OSError:
            continue

    inside_any = False
    for root in resolved_roots:
        try:
            if resolved.is_relative_to(root):
                inside_any = True
                break
        except ValueError:
            continue

    if not inside_any:
        raise RuntimeError(
            f"Refusing to delete {resolved}: outside allowed roots "
            f"({', '.join(str(r) for r in resolved_roots)})"
        )

    try:
        if not is_link and not path.exists():
            _print(f"  [skip] {path} (does not exist)", printer=printer)
            return True
    except OSError as exc:
        _print(f"  [error] could not stat {path}: {exc}", printer=printer)
        return False

    try:
        if is_link:
            _unlink_link(path)
        elif path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        else:
            _print(f"  [skip] {path} (unsupported file type)", printer=printer)
            return True
    except PermissionError as exc:
        _print(f"  [error] permission denied removing {path}: {exc}", printer=printer)
        return False
    except OSError as exc:
        _print(f"  [error] failed to remove {path}: {exc}", printer=printer)
        return False

    _print(f"  [removed] {path}", printer=printer)
    return True


def _is_running_from_venv(venv: Path) -> bool:
    """Whether this process executes from ``venv`` rather than merely deleting it."""
    try:
        return (
            Path(sys.executable)
            .resolve(strict=False)
            .is_relative_to(venv.resolve(strict=False))
        )
    except (OSError, ValueError):
        return False


def _is_launched_from(directory: Path) -> bool:
    """Whether a console-script launcher in ``directory`` started this process.

    uv's and pip's launchers set ``sys.argv[0]`` to their own path, less ``.exe``;
    ``python.exe`` is then a child, so the launcher stays locked until we exit.
    """
    if not sys.argv or not sys.argv[0]:
        return False
    try:
        return Path(sys.argv[0]).parent.resolve(strict=False) == directory.resolve(
            strict=False
        )
    except (OSError, ValueError):
        return False


def _powershell_literal(path: Path) -> str:
    """Quote a filesystem path as a single-quoted PowerShell literal."""
    return "'" + str(path).replace("'", "''") + "'"


def _defer_windows_venv_removal(
    venv: Path, *, printer: Callable[[str], None] = print
) -> bool:
    """Schedule a best-effort delete of a directory this process runs from.

    Windows keeps ``python.exe`` and extension modules in the active virtual
    environment open until this command exits, and the ``gaia.exe`` launcher in
    ``~/.gaia/bin`` that started it. The detached helper therefore waits for our
    PID (and a parent launched from ``venv``), retries briefly, and records any
    final failure in the system temp directory instead of hiding a failed cleanup.
    """
    if not _is_windows():
        return False

    log_path = (
        Path(tempfile.gettempdir()) / f"gaia-uninstall-{venv.name}-{os.getpid()}.log"
    )
    escaped_venv = _powershell_literal(venv)
    escaped_log = _powershell_literal(log_path)
    parent_pid = os.getppid()
    command = (
        "$ErrorActionPreference = 'Stop'; "
        f"$pidToWait = {os.getpid()}; "
        f"$parentPidToWait = {parent_pid}; "
        f"$target = {escaped_venv}; "
        f"$log = {escaped_log}; "
        "try { "
        "Wait-Process -Id $pidToWait -ErrorAction SilentlyContinue; "
        "if ($parentPidToWait -gt 1) { "
        "$parent = Get-Process -Id $parentPidToWait -ErrorAction SilentlyContinue; "
        "if ($parent -and $parent.Path -and $parent.Path.StartsWith($target, [StringComparison]::OrdinalIgnoreCase)) { "
        "Wait-Process -Id $parentPidToWait -ErrorAction SilentlyContinue "
        "} "
        "} "
        "for ($attempt = 0; $attempt -lt 20 -and (Test-Path -LiteralPath $target); $attempt++) { "
        "try { Remove-Item -LiteralPath $target -Recurse -Force -ErrorAction Stop } "
        "catch { Start-Sleep -Milliseconds 500 } "
        "} "
        "if (Test-Path -LiteralPath $target) { "
        'throw "Could not remove $target after waiting for GAIA to exit." '
        "} "
        "Remove-Item -LiteralPath $log -Force -ErrorAction SilentlyContinue "
        "} catch { $_ | Out-File -LiteralPath $log -Encoding utf8 }"
    )
    try:
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    except OSError as exc:
        _print(f"  [error] could not defer removal of {venv}: {exc}", printer=printer)
        return False

    _print(
        f"  [deferred] {venv} will be removed when this GAIA process exits "
        f"(failure log: {log_path})",
        printer=printer,
    )
    return True


def _remove_lemonade(printer: Callable[[str], None] = print) -> bool:
    """Remove a system-wide Lemonade Server, if one is installed.

    Returns False only when the installation check itself failed, because then
    "not installed" would be a guess and the caller must not report success. A
    removal that fails after a good check is reported as a warning and returns
    True, so the rest of the uninstall flow proceeds.
    """
    from gaia.installer.lemonade_installer import LemonadeInstaller

    _print("  [lemonade] attempting to uninstall Lemonade Server...", printer=printer)
    installer = LemonadeInstaller()
    info = installer.check_installation()
    if info.check_failed:
        _print(
            f"  [lemonade] installation check failed: {info.error}",
            printer=printer,
        )
        _print(
            "  [lemonade] skipped removal — uninstall Lemonade Server by hand "
            "if it is present",
            printer=printer,
        )
        return False
    if not info.installed:
        _print("  [lemonade] not installed — nothing to do", printer=printer)
        return True

    result = installer.uninstall(silent=True)
    if result.success:
        _print("  [lemonade] uninstalled Lemonade Server", printer=printer)
    else:
        _print(
            f"  [lemonade] could not uninstall Lemonade Server: {result.error}",
            printer=printer,
        )
    return True


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def execute_plan(
    plan: UninstallPlan,
    *,
    allowed_roots: List[Path],
    home: Optional[Path] = None,
    printer: Callable[[str], None] = print,
) -> int:
    """Execute a plan and return the exit code.

    ``allowed_roots`` is forwarded to :func:`_remove_path` so every delete
    is containment-checked against the GAIA-owned directories. A refusal is
    reported and downgrades the exit code to ``EXIT_FS_ERROR``; it must not
    abort the run, or an earlier path being already deleted would leave a
    half-uninstalled tree behind.
    """
    all_ok = True
    venv_path = _gaia_home(home) / "venv"
    bin_path = _gaia_home(home) / "bin"

    for message in plan.blocked_edits:
        _print(f"  [error] {message}", printer=printer)
        all_ok = False

    def _remove(path: Path) -> None:
        nonlocal all_ok
        # Windows cannot delete the active venv's interpreter or extension
        # modules, nor the ~/.gaia/bin launcher that started us. Defer these
        # known GAIA-owned paths before rmtree can leave a partial tree behind.
        if (
            _is_windows()
            and not _is_link(path)
            and (
                (path == venv_path and _is_running_from_venv(path))
                or (path == bin_path and _is_launched_from(path))
            )
        ):
            if not _defer_windows_venv_removal(path, printer=printer):
                all_ok = False
            return

        try:
            if _remove_path(path, allowed_roots=allowed_roots, printer=printer):
                return
        except RuntimeError as exc:
            _print(f"  [error] {exc}", printer=printer)
            all_ok = False
            return

        all_ok = False

    # Before the venv goes: clearing credentials imports GAIA modules from it.
    if plan.clear_credentials and not _clear_credentials(printer=printer):
        all_ok = False

    for path in plan.unique_paths():
        _remove(path)

    if plan.shim_path is not None:
        if not _remove_shim(plan.shim_path, _gaia_home(home), printer):
            all_ok = False

    if plan.purge_models_path is not None:
        _remove(plan.purge_models_path)

    if plan.purge_hf_cache_path is not None:
        _remove(plan.purge_hf_cache_path)

    allowed_dirs = _installer_posix_path_dirs(home)
    for rc in plan.rc_files:
        if not _edit_rc_file(rc, allowed_dirs, printer=printer):
            all_ok = False

    if plan.windows_path_entries:
        if not _remove_windows_path_entries(home, printer=printer):
            all_ok = False

    if plan.purge_lemonade:
        if not _remove_lemonade(printer=printer):
            all_ok = False

    if any(label == "--purge" for label, _ in plan.tiered_paths):
        gaia_home = _gaia_home(home).resolve(strict=False)
        kept = [path.name for path in _kept_entries(plan, gaia_home)]
        if kept:
            _print(f"  [kept] in {gaia_home}: {', '.join(kept)}", printer=printer)

    _print(printer=printer)
    if all_ok:
        message = "gaia uninstall: done."
        if plan.model_notice:
            message += " " + plan.model_notice
        _print(message, printer=printer)
        return EXIT_OK

    _print(
        "gaia uninstall: completed with errors (see messages above).",
        printer=printer,
    )
    return EXIT_FS_ERROR


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def run(
    args: argparse.Namespace,
    *,
    home: Optional[Path] = None,
    printer: Callable[[str], None] = print,
    input_fn: Callable[[str], str] = input,
) -> int:
    """Run ``gaia uninstall`` from a parsed argparse namespace.

    Kept as a thin wrapper so tests can feed it a crafted namespace plus
    fake I/O functions without touching the real shell.
    """
    venv: bool = bool(getattr(args, "venv", False))
    purge: bool = bool(getattr(args, "purge", False))
    purge_lemonade: bool = bool(getattr(args, "purge_lemonade", False))
    purge_models: bool = bool(getattr(args, "purge_models", False))
    purge_hf_cache: bool = bool(getattr(args, "purge_hf_cache", False))
    dry_run: bool = bool(getattr(args, "dry_run", False))
    yes: bool = bool(getattr(args, "yes", False))

    # Validate: extras require --purge. Use EXIT_USAGE (64, BSD EX_USAGE)
    # so NSIS / postrm hooks can distinguish "bad flags" from a real I/O
    # failure and avoid triggering a reinstall retry.
    if purge_lemonade and not purge:
        _print(
            "error: --purge-lemonade requires --purge.",
            printer=printer,
        )
        _print(
            "       Re-run as: gaia uninstall --purge --purge-lemonade",
            printer=printer,
        )
        return EXIT_USAGE

    if purge_models and not purge:
        _print(
            "error: --purge-models requires --purge.",
            printer=printer,
        )
        _print(
            "       Re-run as: gaia uninstall --purge --purge-models",
            printer=printer,
        )
        return EXIT_USAGE

    if purge_hf_cache and not purge:
        _print(
            "error: --purge-hf-cache requires --purge.",
            printer=printer,
        )
        _print(
            "       Re-run as: gaia uninstall --purge --purge-hf-cache",
            printer=printer,
        )
        return EXIT_USAGE

    # No flags at all → friendly help (always exit 0, never crash even when
    # stdin is closed).
    if not (
        venv or purge or purge_lemonade or purge_models or purge_hf_cache or dry_run
    ):
        _print_no_flags_help(printer=printer)
        return EXIT_OK

    # Safety guardrail: refuse to Tier-3 purge on non-TTY stdin without an
    # explicit --yes. _should_skip_prompt() auto-skips confirmation when
    # stdin isn't a tty (needed for silent NSIS / postrm runs), which is
    # safe for Tier 2 but would silently nuke ~/.gaia/chat + documents on
    # Tier 3 if something accidentally pipes to us (cron, build job, etc.).
    if purge and not dry_run and not yes and not _stdin_is_tty():
        _print(
            "error: Refusing to --purge without --yes on non-interactive stdin. "
            "Pass --yes to confirm deletion of ~/.gaia/ user data.",
            printer=printer,
        )
        return EXIT_ABORTED

    try:
        plan = build_plan(
            venv=venv,
            purge=purge,
            purge_lemonade=purge_lemonade,
            purge_models=purge_models,
            purge_hf_cache=purge_hf_cache,
            home=home,
        )
    except _ModelCleanupBlocked as exc:
        action = "[dry-run] Would stop" if dry_run else "Stopped"
        _print(f"{action} before uninstalling. {exc}", printer=printer)
        _print("No files were modified.", printer=printer)
        return EXIT_OK if dry_run else EXIT_ABORTED
    except UnsafeGaiaHomeError as exc:
        _print(f"error: {exc}", printer=printer)
        return EXIT_USAGE

    if plan.is_empty() and dry_run:
        _print("[dry-run] Nothing to do — no tier or extras selected.", printer=printer)
        return EXIT_OK

    if plan.is_empty():
        _print_no_flags_help(printer=printer)
        return EXIT_OK

    resolved_home = _gaia_home(home).resolve(strict=False)
    _print_plan(plan, dry_run=dry_run, gaia_home=resolved_home, printer=printer)

    if dry_run:
        _print("[dry-run] No files were modified.", printer=printer)
        return EXIT_OK

    if purge and _refuse_running_embedded_purge(home, printer=printer):
        return EXIT_ABORTED

    if not _should_skip_prompt(yes):
        prompt = (
            f"Permanently delete the above, including what GAIA remembers about "
            f"you, from {resolved_home}? [y/N]: "
            if purge
            else "Continue? [y/N]: "
        )
        if not _confirm(prompt, input_fn=input_fn):
            _print("Aborted. Nothing was removed.", printer=printer)
            return EXIT_ABORTED

    if plan.stop_daemon and not _stop_daemon(printer=printer):
        return EXIT_ABORTED

    # Windows data-loss guard: gaia.log is held open by a FileHandler
    # attached by gaia.logger. Detach + close it before rmtree walks into
    # ~/.gaia so the file can actually be removed.
    if purge:
        _close_gaia_log_handlers(home=home)

    allowed_roots = _safe_roots(home)
    return execute_plan(plan, allowed_roots=allowed_roots, home=home, printer=printer)


def register_subparser(
    subparsers: "argparse._SubParsersAction",
    parent_parser: Optional[argparse.ArgumentParser] = None,
) -> argparse.ArgumentParser:
    """Attach the ``uninstall`` subcommand to ``subparsers``.

    Called from ``gaia.cli`` so the CLI registration stays close to every
    other subcommand while the implementation lives in this module.
    """
    parents = [parent_parser] if parent_parser is not None else []
    parser = subparsers.add_parser(
        "uninstall",
        help="Uninstall GAIA components (tiered cleanup of ~/.gaia and caches)",
        description=(
            "Tiered cleanup of the GAIA Python install. "
            "Default (no flags) prints a help message and exits. "
            "Use --dry-run first to preview what would be removed."
        ),
        parents=parents,
    )
    parser.add_argument(
        "--venv",
        action="store_true",
        help="Tier 2: remove ~/.gaia/venv/",
    )
    parser.add_argument(
        "--purge",
        action="store_true",
        help=(
            "Tier 3: remove venv + chats + documents + memory, file and "
            "scratchpad indexes, goals, sessions, config.json, installed agents, "
            "caches + embedded Lemonade + electron config and logs + installer "
            "binaries (~/.gaia/bin) + traces + daemon state (~/.gaia/host, "
            "stopping the daemon first) + GAIA's sign-ins and API keys in the OS "
            "credential store + the desktop app's ~/.local/bin/gaia shim, and "
            "the installer's shell rc / user PATH edits. Keeps ~/.gaia itself, "
            "mcp_servers.json, connectors/ and skills/. Implies --venv."
        ),
    )
    parser.add_argument(
        "--purge-lemonade",
        action="store_true",
        dest="purge_lemonade",
        help="Also uninstall a system-wide Lemonade Server (requires --purge).",
    )
    parser.add_argument(
        "--purge-models",
        action="store_true",
        dest="purge_models",
        help="Remove only the legacy Lemonade model cache (requires --purge).",
    )
    parser.add_argument(
        "--purge-hf-cache",
        action="store_true",
        dest="purge_hf_cache",
        help=(
            "Remove the entire shared Hugging Face hub cache, including downloads "
            "used by other apps (HF_HUB_CACHE, HF_HOME/hub or "
            "~/.cache/huggingface/hub). Requires --purge."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="Show what would be removed without touching the filesystem.",
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help=(
            "Skip the interactive confirmation prompt. Also auto-skipped "
            "when stdin is not a TTY (Tier 2 only; --purge always needs "
            "--yes on non-TTY stdin)."
        ),
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Standalone entry point, useful for ``python -m`` style invocation."""
    parser = argparse.ArgumentParser(
        prog="gaia uninstall",
        description="Tiered cleanup of the GAIA Python install.",
    )
    parser.add_argument("--venv", action="store_true")
    parser.add_argument("--purge", action="store_true")
    parser.add_argument("--purge-lemonade", action="store_true", dest="purge_lemonade")
    parser.add_argument("--purge-models", action="store_true", dest="purge_models")
    parser.add_argument("--purge-hf-cache", action="store_true", dest="purge_hf_cache")
    parser.add_argument("--dry-run", action="store_true", dest="dry_run")
    parser.add_argument("--yes", "-y", action="store_true")
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
