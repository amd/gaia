# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Finding the gaiacpp binary the way the GAIA apps find it."""

from __future__ import annotations

import functools
import os
import sys
from collections import deque
from pathlib import Path
from typing import Deque, Dict, List, Optional, Sequence, Union

from gaia.gaiacpp_client.errors import GaiacppNotFoundError

PathLike = Union[str, "os.PathLike[str]"]

#: How much of gaiacpp's stderr is kept for an error message.
STDERR_TAIL_LINES = 40


def find_gaiacpp(binary: Optional[PathLike] = None) -> Path:
    """The gaiacpp to run.

    *binary* names one outright. Otherwise the search is GAIA's own:
    ``GAIA_GAIACPP_PATH``, then the copy GAIA downloaded (checked against its
    download record), then beside a packaged ``gaia``.

    Raises:
        GaiacppNotFoundError: none was found, or the one found fails its checksum.
    """
    if binary is not None:
        path = Path(binary)
        if not path.is_file():
            raise GaiacppNotFoundError(
                f"{path} is not a file. Pass the path of a gaiacpp binary, or "
                "leave it out to use the one GAIA installed."
            )
        return path

    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import IntegrityError

    try:
        found = fetch.verified_native_flagship()
    except IntegrityError as e:
        raise GaiacppNotFoundError(str(e)) from e
    if found is None:
        looked = ", ".join(str(p) for p in fetch.native_flagship_candidates())
        raise GaiacppNotFoundError(
            f"gaiacpp, the GAIA agent, isn't installed (looked in {looked}). "
            "Install GAIA from https://amd-gaia.ai, or point "
            f"{fetch.NATIVE_FLAGSHIP_PATH_ENV} at a gaiacpp build of your own "
            "(docs: https://amd-gaia.ai/docs/cpp/setup)."
        )
    return found


TOOLHOST_PYTHON_ENV = "GAIA_TOOLHOST_PYTHON"


def toolhost_python() -> Optional[str]:
    """The Python gaiacpp's tool host runs with, or None when there is none.

    From source, this interpreter. A frozen program can't run ``-m
    gaia.toolhost`` itself, so there it is the installed ``gaia-agent``, whose
    binary runs ``-I -X utf8 -m gaia.toolhost`` as Python does; with none
    installed, gaiacpp gets no Python and the tools the host serves stay off.
    """
    if not getattr(sys, "frozen", False):
        return sys.executable or None
    agent = installed_gaia_agent()
    return str(agent) if agent is not None else None


@functools.lru_cache(maxsize=1)
def installed_gaia_agent() -> Optional[Path]:
    """The verified ``gaia-agent`` GAIA installed, without downloading one.

    Checked once per process: the check hashes the whole binary.

    A copy that fails its checksum is logged and not used: gaiacpp runs without
    the tool host rather than run a binary GAIA can't vouch for.
    """
    import logging

    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import IntegrityError

    log = logging.getLogger(__name__)
    try:
        found = fetch.hub_installed_binary(fetch.FLAGSHIP_AGENT_ID)
        if found is None:
            placed = fetch.installer_verified_binary(fetch.FLAGSHIP_AGENT_ID)
            found = placed.binary_path if placed is not None else None
    except IntegrityError as e:
        log.error(
            "gaiacpp gets no Python tool host: the installed gaia-agent failed its "
            "check (%s). Run `gaia init` to reinstall it.",
            e,
        )
        return None
    if found is None:
        log.warning(
            "gaiacpp gets no Python tool host: no gaia-agent is installed, so "
            "app_help, run_python, skills' own tools and workspace mode's sandbox "
            "are off. Run `gaia init` to install it."
        )
    return found


def child_env(extra: Optional[Dict[str, str]]) -> Dict[str, str]:
    """This process's environment with *extra* on top.

    gaiacpp runs a loaded skill's own Python tools with this interpreter
    (``python -m gaia.toolhost``), unless the environment names another; a
    frozen program names the installed ``gaia-agent`` (:func:`toolhost_python`).
    """
    env = dict(os.environ)
    python = toolhost_python()
    if python:
        env.setdefault(TOOLHOST_PYTHON_ENV, python)
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def own_group_kwargs() -> dict:
    """Popen kwargs for a gaiacpp that can be stopped with everything it started.

    POSIX: its own session, which ``kill_tree`` signals as a group. Windows: no
    console window; ``kill_tree`` follows the process tree there.
    """
    if sys.platform != "win32":
        return {"start_new_session": True}
    from gaia.utils.terminal import windows_hidden_popen_kwargs

    return windows_hidden_popen_kwargs()


def common_argv(
    model: Optional[str],
    base_url: Optional[str],
    cwd: Optional[PathLike],
    args: Sequence[str],
) -> List[str]:
    """The switches both ways of running gaiacpp share."""
    argv: List[str] = []
    if model:
        argv += ["--model", model]
    if base_url:
        argv += ["--base-url", base_url]
    if cwd is not None:
        argv += ["--cwd", str(cwd)]
    argv += [str(a) for a in args]
    return argv


class StderrTail:
    """The last lines gaiacpp wrote to stderr, drained so the pipe never fills."""

    def __init__(self) -> None:
        self._lines: Deque[str] = deque(maxlen=STDERR_TAIL_LINES)

    def drain(self, stream) -> None:
        for raw in iter(stream.readline, b""):
            self._lines.append(raw.decode("utf-8", errors="replace").rstrip())

    def text(self) -> str:
        return "\n".join(self._lines)
