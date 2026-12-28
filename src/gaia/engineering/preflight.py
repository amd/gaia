# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Read-only prerequisites for private work and publishing to a personal fork."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from gaia import developer_mode
from gaia.engineering.isolation import isolated_profile
from gaia.engineering.store import is_json_integer
from gaia.env import child_env, without_git_overrides
from gaia.gaiacpp_client import find_gaiacpp
from gaia.gaiacpp_client.errors import GaiacppNotFoundError
from gaia.llm import cloud_keys, local_only
from gaia.utils.terminal import windows_hidden_popen_kwargs

UPGRADE = "Update gaiacpp to a build with managed repairs or set GAIA_GAIACPP_PATH."


@lru_cache(maxsize=4)
def _probe(
    binary: str, _modified_ns: int, _size: int, switch: str = "--repair-worktree"
) -> bool:
    """Probe once per binary and switch. Timestamp and size invalidate cached results."""
    # The native parser rejects an unknown switch before it sees --version.
    with isolated_profile() as env:
        result = subprocess.run(
            [binary, switch, "--version"],
            env=env,
            cwd=env["HOME"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=8,
            check=False,
            **windows_hidden_popen_kwargs(),
        )
    return result.returncode == 0 and result.stdout.startswith(b"gaiacpp ")


def _capable(binary, switch="--repair-worktree"):
    try:
        info = Path(binary).stat()
        return _probe(str(binary), info.st_mtime_ns, info.st_size, switch)
    except (OSError, subprocess.TimeoutExpired):
        return False


def repair_binary():
    binary = find_gaiacpp()
    if not _capable(binary):
        raise RuntimeError(UPGRADE)
    return binary


def inbox_binary():
    binary = find_gaiacpp()
    if not _capable(binary, "--inbox-benchmark"):
        raise RuntimeError(
            "Update gaiacpp to a build with the inbox benchmark or set GAIA_GAIACPP_PATH."
        )
    return binary


def fireworks_key() -> str:
    local_only.assert_provider_permitted("Fireworks")
    key = cloud_keys.env_key("fireworks") or cloud_keys.recall_key("fireworks")
    if not key:
        raise RuntimeError(
            "Connect Fireworks in Settings or set FIREWORKS_API_KEY before a GAIA fix."
        )
    return key


def github(*args: str, timeout: float = 15) -> str:
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("Install GitHub CLI (gh) and run gh auth login.")
    try:
        result: subprocess.CompletedProcess[str] = subprocess.run(
            [gh, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
            env=without_git_overrides(
                child_env({"GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1"})
            ),
            **windows_hidden_popen_kwargs(),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "GitHub timed out. Check your connection and retry."
        ) from exc
    if result.returncode:
        # Never return account details, request bodies or credential diagnostics to chat.
        raise RuntimeError(
            "GitHub request failed. Check gh auth status and your connection."
        )
    return result.stdout.strip()


@dataclass(frozen=True)
class Account:
    login: str
    number: int

    @property
    def email(self) -> str:
        return f"{self.number}+{self.login}@users.noreply.github.com"

    def require_fork(self) -> None:
        message = (
            "Create a writable fork of amd/gaia named gaia on your GitHub account."
        )
        try:
            repo = json.loads(github("api", f"repos/{self.login}/gaia"))
        except RuntimeError as exc:
            raise RuntimeError(f"{exc} {message}") from exc
        if (
            repo.get("fork") is not True
            or repo.get("full_name") != f"{self.login}/gaia"
            or repo.get("parent", {}).get("full_name") != "amd/gaia"
            or repo.get("permissions", {}).get("push") is not True
            or repo.get("archived") is not False
        ):
            raise RuntimeError(message)


def account() -> Account:
    """Confirm the active account with GitHub, without requesting its email."""
    profile = json.loads(github("api", "user", "--jq", "{login,id}"))
    login, number = profile.get("login"), profile.get("id")
    if (
        not isinstance(login, str)
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}", login)
        or not is_json_integer(number)
        or number < 1
    ):
        raise RuntimeError("Cannot confirm GitHub account. Run gh auth login.")
    return Account(login, number)


def readiness(*, check_github: bool = False) -> dict:
    """Only an explicit check contacts GitHub. Never return account or key data."""
    git = shutil.which("git") is not None
    gh = shutil.which("gh") is not None
    actions = {}
    if not git:
        actions["git"] = "Install Git and put git on PATH."
    if not developer_mode.interpreter():
        actions["python"] = (
            "Select a GAIA Python environment with pytest using GAIA_ENGINEERING_PYTHON for tests and preview."
        )
    if not shutil.which("node") or not shutil.which("npm"):
        actions["node"] = "Install Node.js and npm for Agent UI tests and preview."
    if not shutil.which("cmake"):
        actions["cmake"] = "Install CMake and a C++ toolchain for native repairs."
    try:
        native = _capable(find_gaiacpp())
        if not native:
            actions["upgrade"] = UPGRADE
    except GaiacppNotFoundError:
        native = False
        actions["native"] = "Install gaiacpp with gaia init or set GAIA_GAIACPP_PATH."
    cloud = not local_only.cloud_blocked()
    fireworks = cloud and bool(
        cloud_keys.env_key("fireworks") or cloud_keys.recall_key("fireworks")
    )
    if not cloud:
        actions["policy"] = "Local only blocks cloud repairs."
    elif not fireworks:
        actions["fireworks"] = "Connect Fireworks in Settings or set FIREWORKS_API_KEY."
    signed_in = fork = None
    if not gh:
        actions["gh"] = "Install GitHub CLI and run gh auth login to publish."
    elif check_github and cloud:
        signed_in = fork = False
        try:
            owner = account()
            signed_in = True
            owner.require_fork()
            fork = True
        except (RuntimeError, ValueError, OSError):
            if signed_in:
                actions["fork"] = (
                    "Check your connection and create a writable fork of amd/gaia named gaia."
                )
            else:
                actions["auth"] = "Run gh auth status and check your connection."
    return {
        "git": git,
        "gaiacpp": native,
        "fireworks_configured": fireworks,
        "gh": gh,
        "github_signed_in": signed_in,
        "writable_fork": fork,
        "repair_prerequisites": git and native and fireworks,
        "publication_prerequisites": git and gh and cloud and fork,
        "actions": list(actions.values()),
        "missing": list(actions),
    }
