# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run one verified revision on loopback with its own profile, token and browser origin."""

from __future__ import annotations

import logging
import mailbox
import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

import httpx

from gaia import developer_mode
from gaia.engineering import checks, visual
from gaia.engineering.candidate import current
from gaia.engineering.isolation import (
    CleanupError,
    isolated_profile,
    temporary_directory,
    while_enabled,
)
from gaia.gaiacpp_client import find_gaiacpp
from gaia.utils import process_tree

MAX_LIFETIME = 30 * 60
START_TIMEOUT = 90
SHUTDOWN_TIMEOUT = 60
# Native mail, media and skill helpers use python -I, which ignores PYTHONPATH.
# Bind a short-lived interpreter to this export. The selected installation
# supplies dependencies, with the preview source ahead of the installed GAIA.
_RUNTIME = r"""
import os, sys, sysconfig, venv
from pathlib import Path
folder, runtime = map(Path, sys.argv[1:])
venv.EnvBuilder(with_pip=False).create(runtime)
site = Path(sysconfig.get_path('purelib', vars={'base':str(runtime),'platbase':str(runtime)}))
if not site.resolve().is_relative_to(runtime.resolve()):
    raise RuntimeError('Unexpected preview site directory')
site.mkdir(parents=True, exist_ok=True)
roots = [str(folder/'src'), str(folder/'hub/agents/gaia/python')]
packages = list(dict.fromkeys(sysconfig.get_path(k) for k in ('purelib', 'platlib')))
line = "import sys, site; sys.path[:0] = " + ascii(roots)
for path in packages:
    line += "; site.addsitedir(" + ascii(path) + ")"
(site/'gaia-preview.pth').write_text(line + '\n', encoding='ascii')
"""
# A helper can start and lose its parent between process-tree samples.
# Have the preview interpreter hold its own Windows kill-on-close job
# before importing the app. Only this disposable app and its children
# join the job. The installed app and its shared daemon stay outside.
_WINDOWS_LIFETIME = """
import os
from gaia.utils.end_with_me import end_with_me
end_with_me(os.getpid())
"""
_BOOT = """
import sys
from pathlib import Path
import uvicorn
from gaia.ui import server
root, dist, port = sys.argv[1:]
if not Path(server.__file__).resolve().is_relative_to(Path(root).resolve()):
    raise RuntimeError('Unexpected GAIA installation')
app = server.create_app(webui_dist=dist, port=int(port))
uvicorn.run(app, host="127.0.0.1", port=int(port), access_log=False, log_level="warning")
"""


def _require_verified(repairs, key, revision):
    job = repairs.get(key)
    if (
        job["status"] != "verified"
        or not job.get("verified")
        or job.get("verified") != job.get("revision")
        or job.get("verification_version") != checks.VERIFICATION_VERSION
    ):
        raise ValueError("Only an unchanged, verified fix can be previewed")
    if revision != job["verified"]:
        raise ValueError("Revision does not match the verified fix")


def verified_candidate(repairs, key, revision=None):
    candidate = current(repairs, key, revision)
    _require_verified(repairs, key, candidate.tree)
    return candidate


def _launch_path(port, token):
    # The token belongs to the throwaway server. It never reaches the main
    # browser session or an HTTP proxy. Return only the one-use launch path.
    with httpx.Client(timeout=3, trust_env=False) as client:
        response = client.post(
            f"http://127.0.0.1:{port}/api/auth/launch-code",
            headers={"X-Gaia-UI": "1", "Authorization": "Bearer " + token},
        )
        response.raise_for_status()
        path = response.json()["path"]
    if not re.fullmatch(r"/\?launch=[a-zA-Z0-9_-]{16,128}", path):
        raise ValueError("Unexpected preview launch response")
    return path


def _preview_python(folder, env):
    python = developer_mode.interpreter()
    if not python:
        raise RuntimeError("Preview requires a local GAIA Python installation")
    runtime = Path(env["HOME"]) / "runtime"
    status, _ = checks.run(
        [python, "-I", "-B", "-c", _RUNTIME, str(folder), str(runtime)],
        folder,
        env,
        timeout=60,
    )
    path = runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if status != "passed" or not path.is_file():
        raise RuntimeError("Could not prepare the preview runtime")
    return str(path)


def _preview_agent(folder, env, paths, cache=None):
    if any(p.startswith("cpp/") for p in paths):
        _, native = checks.build_native(folder, env, "gaiacpp", cache)
        if not native:
            raise RuntimeError("Cannot build the preview agent")
    else:
        native = find_gaiacpp()
    # A bundle beside the binary takes precedence over the embedded copy.
    # Copy only edited skill packages, never write beside the installed agent.
    skills = {p.split("/")[2] for p in paths if p.startswith("hub/skills/")}
    if not skills:
        return native
    target = Path(env["HOME"]) / "agent"
    target.mkdir()
    for name in sorted(skills):
        package = folder / "hub/skills" / name
        if not (package / "SKILL.md").is_file() or any(
            p.is_symlink() or p.resolve() != p for p in [package, *package.rglob("*")]
        ):
            raise ValueError("Only complete skill directories can be previewed")
        shutil.copytree(package, target / "skills" / name)
    return Path(shutil.copy2(native, target))


def sample_mailbox(home: Path) -> Path:
    """Exercise the existing offline mail backend with no connected account.

    One thread has an update, and a second one shares its subject. A triage
    fix must retain both conversations, the latest request and the urgent item.
    """
    path = home / "sample.mbox"
    path.touch(exist_ok=False)
    messages = (
        (
            "mobile",
            "Access outage",
            "Our team cannot sign in. Please share an update before our meeting in 30 minutes.",
        ),
        ("venue", "Cedar reservation", "Please pick a room for the workshop."),
        ("build", "Dune release", "Your build succeeded. No action needed."),
        ("fair", "Festival notice", "Welcome to our weekly community newsletter."),
        (
            "update",
            "Re: Cedar reservation",
            "The green room is confirmed. No need to pick a room. Please confirm attendance.",
        ),
        ("library", "Cedar reservation", "Your library loan was extended by a week."),
    )
    now = datetime.now(timezone.utc)
    with closing(mailbox.mbox(str(path), create=False)) as box:
        for i, (name, subject, body) in enumerate(messages):
            message = EmailMessage()
            sender = "venue" if name == "update" else name
            message["From"] = f"{sender}@example.org"
            message["To"] = "reader@example.org"
            message["Subject"] = subject
            message["Date"] = format_datetime(
                now - timedelta(minutes=len(messages) - i)
            )
            message["Message-ID"] = f"<{name}@example.org>"
            if name == "update":
                message["References"] = "<venue@example.org>"
            message["X-Gmail-Labels"] = "Inbox,Unread"
            message.set_content(body)
            box.add(message)
    return path


def _start_server(folder, env, port, native):
    python = _preview_python(folder, env)
    root = folder / "src"
    dist = folder / checks.UI / "dist"
    work = Path(env["HOME"]) / "work"
    work.mkdir()
    env = dict(
        env,
        GAIA_WORKING_DIR=str(work),
        GAIA_ALLOWED_PATHS=str(work),
        GAIA_APP_PID=str(os.getpid()),
        GAIA_GAIACPP_PATH=str(native),
        GAIA_EVAL_MAILBOX=str(sample_mailbox(Path(env["HOME"]))),
        GAIA_UI_TOKEN_FILE=str(Path(env["HOME"]) / "preview-token"),
        GAIA_DEVELOPER_MODE="0",
    )
    options = process_tree.popen_kwargs()
    script = _BOOT
    if os.name == "nt":
        options["creationflags"] |= subprocess.CREATE_NO_WINDOW
        script = _WINDOWS_LIFETIME + script
    return subprocess.Popen(
        [python, "-I", "-B", "-c", script, str(root), str(dist), str(port)],
        cwd=work,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **options,
    )


class Preview:
    """Owned by the local UI. No process IDs, paths or commands are accepted from users."""

    def __init__(self, create_token):
        self._create_token = create_token
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._state = None
        self._link = None
        self._thread = None

    def status(self):
        with self._lock:
            return dict(self._state) if self._state else None

    def _set(self, status, **fields):
        with self._lock:
            self._state.update(status=status, **fields)

    def start(self, repairs, key: str, revision: str):
        repairs.require()
        # Acknowledge a verified revision promptly. The cancelable worker
        # must check the actual Git tree before exporting or running anything.
        _require_verified(repairs, key, revision)
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise ValueError("Stop the active preview first")
            self._cancel.clear()
            self._state = dict(fix_id=key, revision=revision, status="building")
            self._thread = threading.Thread(
                target=self._run,
                args=(repairs, key, revision),
                name="gaia-preview",
                daemon=True,
            )
            self._thread.start()
            return dict(self._state)

    def stop(self, *, wait=False):
        with self._lock:
            self._cancel.set()
            thread = self._thread
            if thread and thread.is_alive():
                self._state["status"] = "stopping"
            else:
                self._state = None
        if wait and thread:
            # The server and disposable profile go first. Removing a full
            # source export plus node_modules can take much longer on Windows.
            # Only application shutdown waits here. Stop in the UI is async.
            thread.join(timeout=SHUTDOWN_TIMEOUT)
            if thread.is_alive():
                logging.getLogger(__name__).warning(
                    "Preview cleanup exceeded the shutdown budget"
                )

    def open(self, repairs, key):
        repairs.require()
        with self._lock:
            if (
                not self._link
                or self._cancel.is_set()
                or not self._state
                or self._state["status"] != "ready"
                or self._state["fix_id"] != key
            ):
                raise ValueError("Preview unavailable")
            port, token = self._link
        path = _launch_path(port, token)
        # A different localhost hostname keeps the user's GAIA cookies and
        # service workers out of the preview, even on the same browser.
        return f"http://gaia-{key}.localhost:{port}" + path

    def _run(self, repairs, key, revision):
        def require():
            if self._cancel.is_set():
                raise PermissionError("Preview stopped")
            repairs.require()

        try:
            with (
                while_enabled(require),
                temporary_directory("gaia-preview-", preview=True) as tmp,
                isolated_profile(preview=True) as env,
            ):
                folder = Path(tmp) / "source"
                repo = repairs.service.repository
                candidate = verified_candidate(repairs, key, revision)
                require()
                candidate.export(repo, folder)
                require()
                if not repairs.workers.restore_preview(repo.root, candidate, folder):
                    build_env = dict(
                        env,
                        npm_config_cache=str(repo.root / "tools/npm"),
                        VITE_GAIA_REPAIR_PREVIEW="1",
                    )
                    if visual.build_ui(folder, build_env).status != "passed":
                        raise RuntimeError("Cannot build the preview UI")
                    repairs.workers.remember_preview(
                        visual.PreviewBuild.read(repo.root, candidate, folder)
                    )
                require()
                if any(p.startswith("cpp/") for p in candidate.files):
                    self._set("compiling")
                native = _preview_agent(
                    folder, env, candidate.files, repo.root / "tools"
                )
                verified_candidate(repairs, candidate.key, candidate.tree)
                require()
                self._set("starting")
                self._serve(folder, env, native, require)
        except CleanupError:
            # Cancellation should never make a failed deletion look successful.
            logging.getLogger(__name__).error(
                "Could not remove temporary preview files"
            )
            self._set("failed", stage="cleanup")
            return
        except Exception:
            if not self._cancel.is_set():
                with self._lock:
                    stage = self._state["status"]
                    self._state.update(status="failed", stage=stage)
                # The stage comes from this worker. Build errors can include local paths.
                logging.getLogger(__name__).error(
                    "Repair preview failed during %s. Check local build tools.", stage
                )
                return
        with self._lock:
            self._state = None

    def _serve(self, folder, env, native, require):
        port = visual.free_port()
        token_file = Path(env["HOME"]) / "preview-token"
        if token_file.exists() or token_file.is_symlink():
            raise ValueError("Preview must start with a fresh profile")
        token = self._create_token(token_file)
        proc = _start_server(folder, env, port, native)
        # A native chat may detach its own daemon. If the UI crashes we can
        # no longer discover that helper from the parent at shutdown.
        seen = {}
        try:
            deadline = time.monotonic() + START_TIMEOUT
            while proc.poll() is None and time.monotonic() < deadline:
                require()
                process_tree.sample_descendants(proc, seen)
                try:
                    _launch_path(port, token)
                except httpx.ConnectError:
                    self._cancel.wait(0.4)
                    continue
                with self._lock:
                    self._link = (port, token)
                    self._state.update(status="ready")
                break
            else:
                raise RuntimeError("Preview did not start")
            deadline = time.monotonic() + MAX_LIFETIME
            while not self._cancel.wait(0.5) and time.monotonic() < deadline:
                require()
                if proc.poll() is not None:
                    raise RuntimeError("Preview stopped unexpectedly")
                process_tree.sample_descendants(proc, seen)
        finally:
            with self._lock:
                self._link = None
            process_tree.kill_tree(proc, seen=seen)
