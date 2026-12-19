# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Reclaim isolated Chrome profiles even after Windows kills the worker job."""

import logging
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

import psutil

_LOG = logging.getLogger(__name__)


def _plain(info, kind):
    return kind(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _reclaim(root):
    # Keep ownership records outside Chrome's tree so interrupted deletions retry.
    try:
        if not _plain(root.lstat(), stat.S_ISDIR):
            return
        markers = list(root.glob("*.owner"))
    except OSError as exc:
        _LOG.warning("Cannot inspect managed Chrome profiles: %s", exc)
        return
    for marker in markers:
        if not re.fullmatch(r"[0-9a-f]{32}", marker.stem):
            continue
        profile = root / marker.stem
        try:
            info = marker.lstat()
            if not _plain(info, stat.S_ISREG) or info.st_size > 64:
                continue
            record = marker.read_bytes()
            match = re.fullmatch(
                rb"gaia-chrome-v1 ([0-9a-f]{32}) ([1-9][0-9]{0,9})", record
            )
            if not match or match[1] != profile.name.encode():
                continue
            pid = int(match[2])
            if pid > 0x7FFFFFFF or psutil.pid_exists(pid):
                continue
            try:
                info = profile.lstat()
            except FileNotFoundError:
                marker.unlink(missing_ok=True)
                continue
            if not _plain(info, stat.S_ISDIR):
                continue
            shutil.rmtree(profile)
            marker.unlink(missing_ok=True)
        except (OSError, psutil.Error) as exc:
            _LOG.warning("Cannot reclaim managed Chrome profile %s: %s", profile, exc)


def launch_chrome(args, **kwargs):
    root = Path(tempfile.gettempdir()).resolve() / "gaia-cua-profiles"
    root.mkdir(mode=0o700, exist_ok=True)
    if not _plain(root.lstat(), stat.S_ISDIR):
        raise OSError("Expected a private managed Chrome profile directory")
    profile = root / uuid.uuid4().hex
    profile.mkdir(mode=0o700)
    try:
        process = subprocess.Popen(
            [args[0], f"--user-data-dir={profile}", *args[1:]], **kwargs
        )
    except OSError:
        profile.rmdir()
        raise
    try:
        with profile.with_suffix(".owner").open("xb") as marker:
            marker.write(f"gaia-chrome-v1 {profile.name} {process.pid}".encode())
    except OSError as exc:
        _LOG.warning("Cannot record managed Chrome profile ownership: %s", exc)
    # Disk cleanup overlaps window startup, never the interaction loop.
    threading.Thread(target=_reclaim, args=(root,), daemon=True).start()
    return process
