# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Managed source cache and worktrees. No operation edits the running installation."""

from __future__ import annotations

import errno
import os
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from gaia.engineering.isolation import current_stop
from gaia.env import child_env, without_git_overrides
from gaia.utils import process_tree
from gaia.utils.terminal import windows_hidden_popen_kwargs

OFFICIAL_REMOTE = "https://github.com/amd/gaia.git"
_OPERATIONS = frozenset(
    "add checkout-index clone commit-tree config diff fetch for-each-ref grep "
    "ls-files ls-remote ls-tree merge-base push read-tree remote rev-parse show status "
    "symbolic-ref update-ref worktree write-tree".split()
)


class ShallowUpdateError(RuntimeError):
    """A fork does not yet contain the parent of a reviewed commit."""


@contextmanager
def repository_lock(path: Path, timeout: float = 15):
    """A bounded OS lock, released by the kernel if a client crashes."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    deadline = time.monotonic() + timeout
    acquired = False
    try:
        while not acquired:
            try:
                if os.name == "nt":
                    import msvcrt  # pylint: disable=import-error

                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "Engineering store is busy; retry after the active operation"
                    ) from None
                if (stop := current_stop.get()) is not None and stop.is_set():
                    raise PermissionError("Developer session stopped") from None
                time.sleep(0.05)
        yield
    finally:
        try:
            if acquired:
                if os.name == "nt":
                    import msvcrt  # pylint: disable=import-error

                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _run_git(cmd, env, timeout, raw) -> subprocess.CompletedProcess[str]:
    stop = current_stop.get()
    errors = "strict" if raw else "replace"

    def result(code: int, out: bytes, err: bytes) -> subprocess.CompletedProcess[str]:
        # Preserve Git's exact line boundaries. Universal newline decoding
        # would let a carriage return in an addition hide its remaining bytes.
        return subprocess.CompletedProcess(
            cmd, code, out.decode("utf-8", errors), err.decode("utf-8", errors)
        )

    if stop is None:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            env=env,
            check=False,
            **windows_hidden_popen_kwargs(),
        )
        return result(proc.returncode, proc.stdout, proc.stderr)
    # Background jobs can be stopped even during a clone, a fetch or checkout.
    if stop.is_set():
        raise PermissionError("Developer session stopped")
    with tempfile.TemporaryDirectory(prefix="gaia-git-") as tmp:
        out, err = Path(tmp) / "out", Path(tmp) / "err"
        try:
            code, expired = process_tree.launch(
                cmd,
                cwd=Path.cwd(),
                env=env,
                timeout_s=timeout,
                stop=stop,
                stdout_path=out,
                stderr_path=err,
                kill_leftovers=True,
                hide_window=True,
            )
        except process_tree.Stopped:
            raise PermissionError("Developer session stopped") from None
        if expired:
            raise subprocess.TimeoutExpired(cmd, timeout)
        return result(code, out.read_bytes(), err.read_bytes())


def repair_branch(key: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("Invalid repair ID")
    return f"gaia/engineering-{key}"


class Repository:
    """Only the host selects the cache/remote; model tools receive a job ID."""

    def __init__(
        self, cache_root: Path, *, remote: str = OFFICIAL_REMOTE, timeout: float = 120
    ):
        if Path(cache_root).is_symlink():
            raise ValueError("Repository cache must not be a symlink")
        self.root = Path(cache_root).expanduser().resolve()
        self.repo = self.root / "repos" / "gaia.git"
        self.remote = remote
        self.timeout = timeout

    def git(
        self,
        *args: str,
        extra_env: dict | None = None,
        raw: bool = False,
        allow_no_match: bool = False,
    ) -> str:
        binary = shutil.which("git")
        if not binary:
            raise RuntimeError("Install Git and put git on PATH, then retry setup.")
        env = without_git_overrides(child_env({"GIT_TERMINAL_PROMPT": "0"}))
        # The source is public. A personal checkout's URL rewrites, global
        # attributes, external filters and credential helpers do not belong here.
        env.update(
            GIT_NO_REPLACE_OBJECTS="1",
            GIT_LITERAL_PATHSPECS="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        if extra_env:
            env.update(extra_env)
        try:
            result = _run_git(
                [
                    binary,
                    "-c",
                    "core.hooksPath=" + os.devnull,
                    "-c",
                    "core.fsmonitor=false",
                    "-c",
                    "core.longpaths=true",
                    "-c",
                    "core.autocrlf=input",
                    "-c",
                    "checkout.workers=6",
                    *args,
                ],
                env=env,
                timeout=self.timeout,
                raw=raw,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"Git timed out after {self.timeout:g}s. Check the network and retry."
            ) from None
        if (
            allow_no_match
            and result.returncode == 1
            and not result.stderr
            and not result.stdout
        ):
            return ""
        if result.returncode:
            # Errors may echo a local path, account name or remote response.
            # Even a process that exits without stderr has an actionable code.
            operation = next((arg for arg in args if arg in _OPERATIONS), "operation")
            if operation == "push" and "shallow update" in result.stderr.lower():
                raise ShallowUpdateError("Git refused a shallow update")
            raise RuntimeError(f"Git {operation} failed (exit {result.returncode}).")
        return result.stdout if raw else result.stdout.strip()

    def _check_repo(self) -> None:
        if self.repo.is_symlink() or self.repo.parent.resolve() != self.repo.parent:
            raise ValueError("Source cache cannot be a symlink")
        if (
            self.git("--git-dir", str(self.repo), "rev-parse", "--is-bare-repository")
            != "true"
        ):
            raise ValueError("Expected a bare GAIA source cache")
        if (
            self.git("--git-dir", str(self.repo), "remote", "get-url", "origin")
            != self.remote
        ):
            raise ValueError(
                "Cached GAIA remote does not match the configured official source"
            )

    def ensure_clone(self) -> dict:
        from gaia.engineering.store import private_directory

        private_directory(self.root)
        with repository_lock(self.root / "repository.lock", timeout=self.timeout):
            if self.repo.parent.resolve() != self.repo.parent:
                raise ValueError("Source cache cannot be a symlink")
            self.repo.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not self.repo.exists():
                staging = Path(tempfile.mkdtemp(prefix="clone-", dir=self.repo.parent))
                try:
                    self.git(
                        "clone",
                        "--bare",
                        "--single-branch",
                        "--no-tags",
                        "--depth=1",
                        "--",
                        self.remote,
                        str(staging / "gaia.git"),
                    )
                    os.replace(staging / "gaia.git", self.repo)
                finally:
                    shutil.rmtree(staging)
            self._check_repo()
            self.git(
                "--git-dir",
                str(self.repo),
                "fetch",
                "--no-tags",
                "origin",
                "+HEAD:refs/gaia/upstream",
            )
            head = self.git(
                "--git-dir", str(self.repo), "rev-parse", "refs/gaia/upstream^{commit}"
            )
            return {
                "path": str(self.repo),
                "head": head,
                "fetched_at": time.time(),
                "remote": self.remote,
            }

    def tested_base(self, commit: str) -> str:
        """Keep the self-test's exact commit if a concurrent fetch advanced main."""
        if not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}", commit):
            raise ValueError("Invalid self-test revision")
        self._check_repo()
        # A local worktree commit or an unrelated history must never qualify.
        self.git(
            "--git-dir",
            str(self.repo),
            "merge-base",
            "--is-ancestor",
            commit,
            "refs/gaia/upstream",
        )
        return commit

    def create_worktree(self, job_id: str, base: str = "refs/gaia/upstream") -> dict:
        if not re.fullmatch(r"[a-f0-9]{32}", job_id):
            raise ValueError("Invalid job ID")
        if not re.fullmatch(r"[A-Za-z0-9_./-]+", base) or base.startswith("-"):
            raise ValueError("Invalid base reference")
        with repository_lock(self.root / "repository.lock", timeout=self.timeout):
            self._check_repo()
            base_ref = f"refs/gaia/bases/{job_id}"
            commit = self.git(
                "--git-dir",
                str(self.repo),
                "for-each-ref",
                "--format=%(objectname)",
                base_ref,
            )
            if not commit:
                commit = self.git(
                    "--git-dir",
                    str(self.repo),
                    "rev-parse",
                    "--verify",
                    f"{base}^{{commit}}",
                )
                self.git("--git-dir", str(self.repo), "update-ref", base_ref, commit)
            path = self.root / "worktrees" / job_id
            branch = repair_branch(job_id)
            if path.parent.resolve() != path.parent:
                raise ValueError("Worktree root cannot be a symlink")
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("Worktree cannot be a symlink")
            if path.exists():
                common = Path(
                    self.git("-C", str(path), "rev-parse", "--git-common-dir")
                )
                if not common.is_absolute():
                    common = path / common
                if common.resolve() != self.repo:
                    raise ValueError("Existing path is not this job's GAIA worktree")
                actual_branch = self.git(
                    "-C", str(path), "symbolic-ref", "--short", "HEAD"
                )
                if actual_branch != branch:
                    raise ValueError(
                        "Existing worktree branch changed; investigate before reusing it"
                    )
            else:
                existing = self.git(
                    "--git-dir",
                    str(self.repo),
                    "for-each-ref",
                    "--format=%(objectname)",
                    f"refs/heads/{branch}",
                )
                if existing:
                    self.git(
                        "--git-dir",
                        str(self.repo),
                        "worktree",
                        "add",
                        str(path),
                        branch,
                    )
                else:
                    self.git(
                        "--git-dir",
                        str(self.repo),
                        "worktree",
                        "add",
                        "-b",
                        branch,
                        str(path),
                        commit,
                    )
            return {
                "path": str(path),
                "branch": branch,
                "base_commit": commit,
                "repository": str(self.repo),
            }
