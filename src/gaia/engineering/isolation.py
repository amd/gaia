# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One disposable profile per native repair, test or preview process."""

from __future__ import annotations

import errno
import logging
import tempfile
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from gaia.env import child_env

# In particular, never inherit key stores, account tokens, proxies, a custom
# model URL, Git configuration overrides, PYTHONPATH or an existing GAIA home.
_OS = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE"}


class Workers:
    """Lifetime of one UI host or native chat. No threads until work is requested."""

    def __init__(self, *, keep_previews=False):
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._threads = set()
        self._keep_previews = keep_previews
        self.preview_build = None

    def remember_preview(self, build):
        """Retain only the latest bundle in this developer session."""
        with self._lock:
            self.require()
            if self._keep_previews:
                self.preview_build = build

    def restore_preview(self, root, candidate, folder: Path) -> bool:
        # Keep the reference only for the copy. The server may continue
        # running for 30 minutes after another fix replaces this bundle.
        self.require()
        build = self.preview_build
        return build is not None and build.restore(root, candidate, folder)

    def require(self):
        if self._closed.is_set():
            raise PermissionError("The developer session ended")

    def start(self, name, work, *args):
        def run():
            try:
                work(*args)
            finally:
                with self._lock:
                    self._threads.discard(threading.current_thread())

        with self._lock:
            self.require()
            thread = threading.Thread(target=run, name=name, daemon=True)
            self._threads.add(thread)
            try:
                thread.start()
            except RuntimeError:
                self._threads.remove(thread)
                raise

    def close(self, timeout=8):
        """Revoke outstanding grants before allowing a bounded time for cleanup."""
        with self._lock:
            self._closed.set()
            self.preview_build = None
            pending = list(self._threads)
        deadline = time.monotonic() + timeout
        for thread in pending:
            thread.join(max(0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in pending):
            logging.getLogger(__name__).warning(
                "Developer worker cleanup exceeded the shutdown budget"
            )


class Revocation(threading.Event):
    """Recheck policy while a worker runs, without a polling thread per repair."""

    def __init__(self, require):
        super().__init__()
        self.require = require
        self.next_check = 0

    def is_set(self):
        now = time.monotonic()
        if not super().is_set() and now >= self.next_check:
            self.next_check = now + 0.5
            try:
                self.require()
            except Exception:
                # An unreadable grant is a revoked grant. launch() kills the process tree.
                self.set()
                logging.getLogger(__name__).info(
                    "Stopping developer work because permission could not be confirmed"
                )
        return super().is_set()


current_stop = ContextVar("developer_stop", default=None)


@contextmanager
def while_enabled(require):
    require()
    token = current_stop.set(Revocation(require))
    try:
        yield
    finally:
        current_stop.reset(token)


class CleanupError(RuntimeError):
    """A developer export or profile could not be removed."""


@contextmanager
def temporary_directory(prefix: str, *, preview=False):
    """Allow Windows a short time to release files after child processes exit."""
    folder = tempfile.TemporaryDirectory(prefix=prefix)
    try:
        yield folder.name
    finally:
        # Native shutdown allows 5 s for both an export and a profile.
        # Preview has a separate 60 s window. Its handles can remain locked
        # for several seconds on Windows, so allow it 6.5 s per directory.
        pauses: tuple[float, ...] = (0, 0.1, 0.4, 1.0)
        if preview:
            pauses += (2.0, 3.0)
        for pause in pauses:
            if pause:
                time.sleep(pause)
            try:
                folder.cleanup()
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EBUSY, errno.ENOTEMPTY):
                    raise CleanupError("Could not remove temporary files") from None
        else:
            raise CleanupError("Temporary files are still in use") from None


@contextmanager
def isolated_profile(*, cloud_model=False, preview=False):
    """Keep runtime state outside both the source tree and the user's profile.

    This limits inherited configuration. Executing candidate code still
    requires the person's permission and is not an OS sandbox.
    """
    with temporary_directory("gaia-dev-", preview=preview) as tmp:
        home = Path(tmp)
        if not cloud_model:
            (home / "policy.json").write_text(
                '{"network_policy":"local_ai_only"}', encoding="utf-8"
            )
        env = {k: v for k, v in child_env().items() if k.upper() in _OS}
        env.update(
            HOME=tmp,
            USERPROFILE=tmp,
            LOCALAPPDATA=tmp,
            APPDATA=tmp,
            XDG_CONFIG_HOME=tmp,
            XDG_CACHE_HOME=tmp,
            TEMP=tmp,
            TMP=tmp,
            TMPDIR=tmp,
            GAIA_HOME=str(home / "gaia"),
            GAIA_NO_DOTENV="1",
            GAIA_DEVELOPER_MODE="0",
            GAIA_POLICY_FILE=str(home / "policy.json"),
            PYTHONUTF8="1",
            PYTHONDONTWRITEBYTECODE="1",
            PYTHONNOUSERSITE="1",
            # The OS credential vault can outlive HOME and APPDATA.
            PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",
            PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
            GIT_TERMINAL_PROMPT="0",
        )
        yield env
